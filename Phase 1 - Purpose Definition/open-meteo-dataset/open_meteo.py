#!/usr/bin/env python3
"""Download Open-Meteo (ERA5-Land weather + CAMS air quality) for Trento and
build hourly + daily aggregates aligned to fixed UTC+01:00.

Both API calls use timezone=UTC. Timestamps are converted to fixed +01:00 to
match Meteotrentino and APPA. Daily aggregates are computed in Python on the
fixed +01:00 calendar day (not UTC, not Europe/Berlin DST day).

Outputs (under openmeteo_trento/):
  weather_hourly_utc.csv    raw ERA5-Land hourly (UTC)
  weather_hourly.csv        hourly, fixed +01:00
  weather_daily.csv         daily aggregates for CQ1.3, CQ3.2, CQ4.3
  aq_hourly_utc.csv         raw CAMS AQ hourly (UTC)
  aq_hourly.csv             hourly, fixed +01:00
  aq_daily.csv              daily means for CQ4.5
"""
from io import StringIO
from pathlib import Path

import pandas as pd
import requests

# Centre of Trento (Open-Meteo snaps to the nearest grid cell of each model)
LAT = 46.0679
LON = 11.1211
START = '2017-01-01'
END   = '2025-12-31'

TZ_OFFSET_H    = 1     # fixed UTC+01:00 (project convention)
MIN_VALID_HOURS = 18   # confirmed day threshold

ROOT = Path('openmeteo_trento')
ROOT.mkdir(exist_ok=True)

ARCHIVE_URL = 'https://archive-api.open-meteo.com/v1/archive'
AQ_URL      = 'https://air-quality-api.open-meteo.com/v1/air-quality'

# Hourly variables (project domain of interest + CQs)
ARCHIVE_HOURLY = [
    'temperature_2m', 'apparent_temperature', 'precipitation', 'rain',
    'snowfall', 'snow_depth', 'wind_speed_100m', 'wind_direction_100m',
    'weather_code', 'soil_moisture_0_to_7cm', 'soil_temperature_0_to_7cm',
    'pressure_msl', 'surface_pressure', 'relative_humidity_2m',
    'dew_point_2m', 'cloud_cover', 'cloud_cover_low', 'cloud_cover_mid',
    'cloud_cover_high', 'is_day',
]

AQ_HOURLY = [
    'pm10', 'pm2_5', 'carbon_monoxide', 'carbon_dioxide',
    'nitrogen_dioxide', 'sulphur_dioxide', 'ozone',
]

# daily aggregates: out_col -> (source_col, function)
WEATHER_DAILY_AGGS = {
    'precipitation_sum':    ('precipitation',        'sum'),
    'soil_moisture_mean':   ('soil_moisture_0_to_7cm', 'mean'),
    'wind_speed_100m_max':  ('wind_speed_100m',      'max'),
    'temperature_2m_max':   ('temperature_2m',       'max'),
    'temperature_2m_min':   ('temperature_2m',       'min'),
    'temperature_2m_mean':  ('temperature_2m',       'mean'),
}
AQ_DAILY_AGGS = {
    'pm10_mean': ('pm10',            'mean'),
    'pm2_5_mean': ('pm2_5',          'mean'),
    'no2_mean': ('nitrogen_dioxide', 'mean'),
    'o3_mean':  ('ozone',            'mean'),
}


def download_hourly(url, variables, out_path):
    params = {
        'latitude': LAT,
        'longitude': LON,
        'start_date': START,
        'end_date': END,
        'hourly': ','.join(variables),
        'timezone': 'UTC',        # do NOT use Europe/Berlin: would inject DST
        'wind_speed_unit': 'ms',  # m/s, not km/h (default)
        'format': 'csv',
    }
    print(f'GET {url} ({len(variables)} vars)')
    r = requests.get(url, params=params, timeout=180)
    r.raise_for_status()
    out_path.write_bytes(r.content)
    print(f'  Wrote {out_path} ({len(r.content):,} bytes)')


def parse_csv(text):
    """Strip the metadata preamble; return a DataFrame with unit-less names."""
    lines = text.splitlines()
    header_idx = None
    for i, line in enumerate(lines):
        if line.startswith('time,'):
            header_idx = i
            break
    if header_idx is None:
        raise ValueError('No "time," header found in Open-Meteo CSV')
    df = pd.read_csv(StringIO('\n'.join(lines[header_idx:])))
    df.columns = [c.split(' (')[0].strip() for c in df.columns]
    return df


def to_fixed_offset(df):
    df['time_utc'] = pd.to_datetime(df['time'])
    df['time_local'] = df['time_utc'] + pd.Timedelta(hours=TZ_OFFSET_H)
    df['date'] = df['time_local'].dt.date
    df['timestamp'] = df['time_local'].dt.strftime(
        f'%Y-%m-%dT%H:%M:%S+{TZ_OFFSET_H:02d}:00'
    )
    return df


def aggregate_daily(df, aggs):
    agg_dict = {'n_hours': ('time_utc', 'count')}
    for out_name, (col, func) in aggs.items():
        if col in df.columns:
            agg_dict[out_name] = (col, func)
    daily = df.groupby('date').agg(**agg_dict).reset_index()
    daily['is_confirmed'] = daily['n_hours'] >= MIN_VALID_HOURS
    daily['date'] = daily['date'].astype(str)
    for col in daily.columns:
        if daily[col].dtype.kind == 'f':
            daily[col] = daily[col].round(3)
    return daily


def main():
    STUDY_START = '2017-01-02'
    STUDY_END   = '2025-12-31'
    weather_raw = ROOT / 'weather_hourly_utc.csv'
    aq_raw      = ROOT / 'aq_hourly_utc.csv'

    # ---------- download ----------
    download_hourly(ARCHIVE_URL, ARCHIVE_HOURLY, weather_raw)
    download_hourly(AQ_URL, AQ_HOURLY, aq_raw)

    # ---------- weather ----------
    print('\nProcessing weather')
    w = parse_csv(weather_raw.read_text(encoding='utf-8'))
    print(f'  Loaded {len(w):,} hourly rows (UTC)')
    w = to_fixed_offset(w)                            # creates 'date' and 'timestamp'
    w = w[(w['date'].astype(str) >= STUDY_START) &
          (w['date'].astype(str) <= STUDY_END)].copy()
    print(f'  After trim: {len(w):,} hourly rows')

    w_cols = ['timestamp'] + [c for c in ARCHIVE_HOURLY if c in w.columns]
    w[w_cols].to_csv(ROOT / 'weather_hourly.csv', index=False)
    print(f'  Wrote {len(w):,} hourly rows -> weather_hourly.csv')

    w_daily = aggregate_daily(w, WEATHER_DAILY_AGGS)
    w_daily.to_csv(ROOT / 'weather_daily.csv', index=False)
    print(f'  Wrote {len(w_daily):,} daily rows -> weather_daily.csv')
    print(f'  Confirmed: {w_daily["is_confirmed"].sum():,} / {len(w_daily):,}')

    # ---------- air quality ----------
    print('\nProcessing air quality')
    a = parse_csv(aq_raw.read_text(encoding='utf-8'))
    print(f'  Loaded {len(a):,} hourly rows (UTC)')
    a = to_fixed_offset(a)
    a = a[(a['date'].astype(str) >= STUDY_START) &
          (a['date'].astype(str) <= STUDY_END)].copy()
    print(f'  After trim: {len(a):,} hourly rows')

    a_cols = ['timestamp'] + [c for c in AQ_HOURLY if c in a.columns]
    a[a_cols].to_csv(ROOT / 'aq_hourly.csv', index=False)
    print(f'  Wrote {len(a):,} hourly rows -> aq_hourly.csv')

    a_daily = aggregate_daily(a, AQ_DAILY_AGGS)
    a_daily.to_csv(ROOT / 'aq_daily.csv', index=False)
    print(f'  Wrote {len(a_daily):,} daily rows -> aq_daily.csv')
    print(f'  Confirmed: {a_daily["is_confirmed"].sum():,} / {len(a_daily):,}')

    # ---------- sanity summary ----------
    print('\nWeather daily — first rows:')
    print(w_daily.head(3).to_string(index=False))
    print('\nAQ daily — first rows:')
    print(a_daily.head(3).to_string(index=False))
    print('\nAQ daily — missingness per variable:')
    print(a_daily[list(AQ_DAILY_AGGS)].isna().sum().to_string())

if __name__ == '__main__':
    main()