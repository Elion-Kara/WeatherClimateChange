#!/usr/bin/env python3
"""Download APPA Trento hourly observations and build cleaned hourly + daily datasets.

Single-run script: downloads all chunks, concatenates them, cleans and aggregates.
Cached chunks in raw/ are reused if present, so an interrupted run can be resumed.

Run: python -m pip install requests pandas
     python download_appa.py

Outputs (under appa_trento_2017_2025/):
  raw/                         cached original CSV chunks
  manifest.csv                 download manifest
  appa_hourly.csv              concatenated raw hourly
  appa_hourly_clean.csv        cleaned hourly
  appa_daily.csv               daily means per station and pollutant
  appa_daily_station_avg.csv   daily station-averaged means for PM10, NO2
"""
import csv
import io
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ----------------------------- download config -----------------------------
START = date(2017, 1, 2)
END = date(2025, 12, 31)
STATIONS = '2,4'  # Parco Santa Chiara, Via Bolzano
BASE = 'https://bollettino.appa.tn.it/aria/opendata/csv'
ROOT = Path('appa_trento_2017_2025')
RAW = ROOT / 'raw'
COMBINED = ROOT / 'appa_hourly.csv'
MANIFEST = ROOT / 'manifest.csv'

# ----------------------------- clean config --------------------------------
OUT_HOURLY = ROOT / 'appa_hourly_clean.csv'
OUT_DAILY = ROOT / 'appa_daily.csv'
OUT_AVG = ROOT / 'appa_daily_station_avg.csv'

STATION_MAP = {
    'Parco S. Chiara': 'Parco Santa Chiara',
    'Via Bolzano': 'Via Bolzano',
}
POLLUTANT_MAP = {
    'Biossido di Azoto': 'NO2',
    'PM10': 'PM10',
    'PM2.5': 'PM2.5',
    'Ozono': 'O3',
    'O3': 'O3',
    'NO2': 'NO2',
}
POLLUTANTS = {'PM10', 'PM2.5', 'NO2', 'O3'}
STATION_AVG_POLLUTANTS = ['PM10', 'NO2']
MIN_VALID_HOURS = 18
TARGET_TZ = 'Etc/GMT-1'  # UTC+01:00 fixed, same as Meteotrentino

COLUMN_RENAME = {
    'Stazione': 'station_raw',
    'Inquinante': 'pollutant_raw',
    'Data': 'date',
    'Ora': 'hour_raw',
    'Valore': 'value_raw',
    'Unità di misura': 'unit',
}


# ================================ download =================================
def parse_csv(payload):
    """Return (header, rows) from an APPA CSV response, robust to delimiters."""
    try:
        text = payload.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = payload.decode('cp1252')git
    if not text.strip() or text.lstrip().startswith('<'):
        raise ValueError('Empty response or HTML/XML instead of CSV')

    candidates = []
    try:
        candidates.append(csv.Sniffer().sniff(text[:8192], delimiters=',;\t').delimiter)
    except csv.Error:
        pass
    for d in (';', ',', '\t'):
        if d not in candidates:
            candidates.append(d)

    last_err = None
    for delim in candidates:
        rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim)
                if any(c.strip() for c in r)]
        if len(rows) >= 2 and len(rows[0]) >= 2 and all(
            len(r) == len(rows[0]) for r in rows[1:]
        ):
            return rows[0], rows[1:]
        last_err = f'delimiter {delim!r}: widths inconsistent'
    raise ValueError(f'No valid CSV dialect found ({last_err})')


def download_all():
    RAW.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.mount('https://', HTTPAdapter(max_retries=Retry(
        total=5, backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods={'GET'}, respect_retry_after_header=True,
    )))
    manifest = []
    header = None
    start = START
    temp = COMBINED.with_suffix('.csv.tmp')
    with temp.open('w', encoding='utf-8', newline='') as out:
        writer = csv.writer(out)
        while start <= END:
            end = min(start + timedelta(days=89), END)
            url = f'{BASE}/{start},{end}/{STATIONS}'
            path = RAW / f'{start}_{end}.csv'
            if path.exists():
                payload = path.read_bytes()
                print(f'Cached: {path.name}')
            else:
                print(f'Downloading: {url}', flush=True)
                response = session.get(url, timeout=(15, 120))
                response.raise_for_status()
                payload = response.content
                parse_csv(payload)  # only cache structurally valid CSVs
                path.write_bytes(payload)
                time.sleep(1)
            current_header, rows = parse_csv(payload)
            if header is None:
                header = current_header
                writer.writerow(header)
            elif current_header != header:
                raise ValueError(f'Header changed in {path}; inspect raw files')
            writer.writerows(rows)
            manifest.append([
                start, end, STATIONS, url,
                str(path.relative_to(ROOT)), len(rows),
            ])
            start = end + timedelta(days=1)
    temp.replace(COMBINED)
    with MANIFEST.open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['start_date', 'end_date', 'station_ids',
                         'source_url', 'raw_file', 'data_rows'])
        writer.writerows(manifest)
    print(f'Finished: {len(manifest)} chunks, {sum(r[5] for r in manifest):,} rows')


# ================================= clean ===================================
def parse_value(v):
    """'25' -> 25.0, '25,3' -> 25.3, '<5' -> 2.5, 'n.d.'/'' -> NA."""
    if pd.isna(v):
        return pd.NA
    s = str(v).strip()
    if s == '' or s.lower() in {'nd', 'n.d.', 'n.d', '-', 'na', 'nan'}:
        return pd.NA
    m = re.match(r'^<\s*(\d+(?:[.,]\d+)?)$', s)
    if m:
        return float(m.group(1).replace(',', '.')) / 2.0
    try:
        return float(s.replace(',', '.'))
    except ValueError:
        return pd.NA


def clean_and_aggregate():
    print(f'\nReading {COMBINED}')
    df = pd.read_csv(COMBINED, dtype=str)
    print(f'Loaded {len(df):,} rows; columns: {list(df.columns)}')

    missing = [k for k in COLUMN_RENAME if k not in df.columns]
    if missing:
        raise SystemExit(f'Missing columns: {missing}')
    df = df.rename(columns=COLUMN_RENAME)

    # Station and pollutant normalisation
    df['station'] = df['station_raw'].map(STATION_MAP)
    unknown_st = df.loc[df['station'].isna(), 'station_raw'].dropna().unique()
    if len(unknown_st):
        print('WARNING unmapped stations:', unknown_st.tolist())

    df['pollutant'] = df['pollutant_raw'].str.strip().map(POLLUTANT_MAP)
    unknown_pol = df.loc[df['pollutant'].isna(), 'pollutant_raw'].dropna().unique()
    if len(unknown_pol):
        print('WARNING unmapped pollutants (dropped):', unknown_pol.tolist())
    print('Pollutants before filter:',
          sorted(df['pollutant'].dropna().unique().tolist()))
    df = df[df['pollutant'].isin(POLLUTANTS)].copy()
    print(f'After pollutant filter: {len(df):,} rows')
    print('Pollutants after filter:',
          sorted(df['pollutant'].dropna().unique().tolist()))

    # Value parsing
    df['value'] = df['value_raw'].apply(parse_value)
    print(f'Missing/invalid values: {df["value"].isna().sum():,}')

    # Hour 1..24 -> offset 0..23 (hour-1 = hours since midnight of date)
    hour_int = pd.to_numeric(df['hour_raw'], errors='coerce') - 1
    bad_h = hour_int.isna().sum()
    if bad_h:
        print(f'WARNING {bad_h} rows with unparseable hour; dropped')
    df = df[hour_int.notna()].copy()
    df['hour_offset'] = hour_int[hour_int.notna()].astype(int)

    df['date_parsed'] = pd.to_datetime(df['date'], format='%Y-%m-%d', errors='coerce')
    bad_d = df['date_parsed'].isna().sum()
    if bad_d:
        print(f'WARNING {bad_d} rows with unparseable date; dropped')
        df = df[df['date_parsed'].notna()].copy()

    df['timestamp_naive'] = df['date_parsed'] + pd.to_timedelta(
        df['hour_offset'], unit='h'
    )

    # DST detection: does every calendar day have 24 records?
    # per_day = (df.groupby(['station', 'pollutant', 'date_parsed'])
    #              .size().reset_index(name='n'))
    # non24 = per_day[per_day['n'] != 24]
    # print(f'Days with !=24 hourly records: {len(non24):,}')
    # if len(non24):
    #     print('Sample non-24-hour days:\n',
    #           non24.head(10).to_string(index=False))
    #     print('→ APPA uses Europe/Rome DST; localising with Europe/Rome.')
    #     source_tz = 'Europe/Rome'
    # else:
    #     print('All days have 24 hours → APPA uses fixed UTC+01:00.')
    #     source_tz = TARGET_TZ
    source_tz = TARGET_TZ

    # Localise per (station, pollutant) and convert to fixed +01:00.
    # On DST fall-back days the naive 02:00 occurs twice: ambiguous=True
    # collapses both to the DST occurrence; the dedup below drops the
    # duplicate. At most 1 hour is lost per DST transition per group.
    df = df.sort_values(['station', 'pollutant', 'timestamp_naive'])
    df['timestamp'] = (
        df.groupby(['station', 'pollutant'])['timestamp_naive']
          .transform(lambda s: s.dt.tz_localize(
              source_tz, ambiguous='raise', nonexistent='raise'
          ).dt.tz_convert(TARGET_TZ))
    )

    valid = df[df['value'].notna()].copy()
    before = len(valid)
    valid = valid.drop_duplicates(subset=['station', 'pollutant', 'timestamp'],
                                  keep='first')
    print(f'Deduplicated after localisation: removed {before - len(valid):,} rows')

    # --- hourly clean ---
    hourly = valid[['station', 'pollutant', 'timestamp', 'value', 'unit']].copy()
    hourly['value'] = hourly['value'].round(2)
    hourly['timestamp'] = hourly['timestamp'].dt.strftime('%Y-%m-%dT%H:%M:%S+01:00')
    hourly.to_csv(OUT_HOURLY, index=False)
    print(f'Wrote {len(hourly):,} hourly rows -> {OUT_HOURLY}')

    # --- daily aggregates (UTC+01:00 calendar day) ---
    valid['date_fixed'] = valid['timestamp'].dt.date
    daily = (valid.groupby(['station', 'pollutant', 'date_fixed'])
                  .agg(daily_mean=('value', 'mean'),
                       valid_hour_count=('value', 'count'),
                       unit=('unit', 'first'))
                  .reset_index()
                  .rename(columns={'date_fixed': 'date'}))
    daily['daily_mean'] = daily['daily_mean'].round(2)
    daily['is_confirmed'] = daily['valid_hour_count'] >= MIN_VALID_HOURS
    daily.to_csv(OUT_DAILY, index=False)
    print(f'Wrote {len(daily):,} daily rows -> {OUT_DAILY}')
    print(f'Confirmed: {daily["is_confirmed"].sum():,} / {len(daily):,}')

    # --- station-averaged daily for PM10 and NO2 (CQ4.5) ---
    sub = daily[daily['pollutant'].isin(STATION_AVG_POLLUTANTS)]
    avg = (sub.groupby(['pollutant', 'date'])
              .agg(daily_mean_avg=('daily_mean', 'mean'),
                   n_stations=('station', 'nunique'),
                   n_confirmed=('is_confirmed', 'sum'))
              .reset_index())
    avg['daily_mean_avg'] = avg['daily_mean_avg'].round(2)
    avg['is_confirmed_avg'] = avg['n_confirmed'] >= 2
    avg.to_csv(OUT_AVG, index=False)
    print(f'Wrote {len(avg):,} station-averaged rows -> {OUT_AVG}')


# ================================== run ====================================
if __name__ == '__main__':
    download_all()
    clean_and_aggregate()