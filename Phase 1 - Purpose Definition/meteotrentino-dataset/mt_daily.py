#!/usr/bin/env python3
"""Build Meteotrentino daily aggregates and derived classifications.

Reads only from the raw subdaily CSV (single source, no reliance on the
already-computed hourly file). Applies the same per-hour rules as
subtohour.py so that precipitation totals and valid-hour counts remain
consistent with the hourly dataset:

  - precipitation (series 10.00): hour complete iff 12/12 records;
                                   daily total = sum of complete hours
  - temperature (series 400.00):  daily Tmin/Tmax = min/max over all
                                   valid subdaily values; valid hour = any
                                   record at that hour

Outputs (under data/):
  meteotrentino_daily.csv                daily aggregates + classifications
  meteotrentino_hot_dry_spells.csv       Hot Dry Spell entities
  meteotrentino_daily_both.csv           combined two-station flags for S4
  meteotrentino_december_evening.csv     on-the-hour Dec 17-21 readings (CQ2.2)
"""
from pathlib import Path
import pandas as pd

INPUT       = Path('data/subdaily.csv')
if not INPUT.exists():
    INPUT   = Path('data/subdaily.csv.gz')
OUT_DAILY   = Path('data/meteotrentino_daily.csv')
OUT_SPELLS  = Path('data/meteotrentino_hot_dry_spells.csv')
OUT_BOTH    = Path('data/meteotrentino_daily_both.csv')
OUT_DEC_EVE = Path('data/meteotrentino_december_evening.csv')

VALID_QUALITY           = {1, 2, 3}
PRECIP_SERIES           = '10.00'
TEMP_SERIES             = '400.00'
PRECIP_RECORDS_PER_HOUR = 12     # 5-min cadence
MIN_VALID_HOURS         = 18
STATIONS                = ['T0129', 'T0135']
STATION_NAME            = {'T0129': 'Laste', 'T0135': 'Roncafort'}


# --------------------------------- load ------------------------------------
def load_subdaily():
    df = pd.read_csv(INPUT, dtype={'series_code': str, 'quality_code': 'Int64'})
    print(f'Loaded {len(df):,} subdaily rows from {INPUT}')
    df = df[df['quality_code'].isin(VALID_QUALITY)].copy()
    print(f'After quality_code filter in {sorted(VALID_QUALITY)}: {len(df):,}')
    df['timestamp'] = pd.to_datetime(df['timestamp'], utc=False)
    df['date'] = df['timestamp'].dt.date
    df['hour_ts'] = df['timestamp'].dt.floor('h')
    df['hour'] = df['timestamp'].dt.hour
    df['minute'] = df['timestamp'].dt.minute
    df['month'] = df['timestamp'].dt.month
    return df


# ------------------------------- precip ------------------------------------
def aggregate_precip(df):
    p = df[df['series_code'] == PRECIP_SERIES].copy()
    print(f'\nPrecipitation rows: {len(p):,}')

    hourly = (
        p.groupby(['station_id', 'date', 'hour_ts'], as_index=False)
         .agg(value=('value', 'sum'), n=('value', 'count'))
    )
    complete = hourly[hourly['n'] == PRECIP_RECORDS_PER_HOUR]
    print(f'Complete precip hours: {len(complete):,} / {len(hourly):,}')

    daily = (
        complete.groupby(['station_id', 'date'], as_index=False)
                .agg(precip_total_mm=('value', 'sum'),
                     valid_precip_hours=('value', 'count'))
    )
    daily['precip_total_mm'] = daily['precip_total_mm'].round(2)
    daily['is_confirmed_precip'] = daily['valid_precip_hours'] >= MIN_VALID_HOURS
    print(f'Precip daily rows: {len(daily):,}; '
          f'confirmed {daily["is_confirmed_precip"].sum():,}')
    return daily


# ------------------------------- temp --------------------------------------
def aggregate_temp(df):
    t = df[df['series_code'] == TEMP_SERIES].copy()
    print(f'\nTemperature rows: {len(t):,}')

    ext = (
        t.groupby(['station_id', 'date'], as_index=False)
         .agg(tmin_c=('value', 'min'),
              tmax_c=('value', 'max'))
    )
    ext['tmin_c'] = ext['tmin_c'].round(2)
    ext['tmax_c'] = ext['tmax_c'].round(2)

    # Hours with at least one valid temperature record (consistent with
    # subtohour.py min_records=1 for series 400.00)
    hrs = (
        t.groupby(['station_id', 'date'])['hour_ts']
         .nunique()
         .rename('valid_temp_hours')
         .reset_index()
    )

    daily = ext.merge(hrs, on=['station_id', 'date'], how='left')
    daily['is_confirmed_temp'] = daily['valid_temp_hours'] >= MIN_VALID_HOURS
    print(f'Temp daily rows: {len(daily):,}; '
          f'confirmed {daily["is_confirmed_temp"].sum():,}')
    return daily


# ------------------------------ combine ------------------------------------
def combine(precip_daily, temp_daily):
    df = precip_daily.merge(temp_daily, on=['station_id', 'date'], how='outer')
    df['date'] = pd.to_datetime(df['date'])
    df['year'] = df['date'].dt.year
    df['month'] = df['date'].dt.month
    df['in_growing_season'] = df['month'].between(4, 9)
    df['growing_season_year'] = df['year'].where(df['in_growing_season'])

    df['is_confirmed_both'] = (
        df['is_confirmed_precip'].fillna(False) &
        df['is_confirmed_temp'].fillna(False)
    )

    df['wet_day'] = (
        df['is_confirmed_precip'].fillna(False) &
        (df['precip_total_mm'] >= 1)
    )
    df['dry_day'] = (
        df['is_confirmed_precip'].fillna(False) &
        (df['precip_total_mm'] < 1)
    )
    df['heavy_precip_day'] = df['wet_day'] & (df['precip_total_mm'] >= 20)
    df['hot_dry_day'] = (
        df['dry_day'] &
        df['is_confirmed_temp'].fillna(False) &
        (df['tmax_c'] >= 30) &
        df['in_growing_season']
    )
    df['frost_day'] = (
        df['is_confirmed_temp'].fillna(False) &
        (df['tmin_c'] < 0)
    )

    df['date'] = df['date'].dt.strftime('%Y-%m-%d')
    df['station_name'] = df['station_id'].map(STATION_NAME)
    return df


# -------------------------- hot dry spells ---------------------------------
def detect_spells(df):
    hot = df[df['hot_dry_day']].copy()
    print(f'\nHot Dry Days: {len(hot):,}')
    if hot.empty:
        df['hot_dry_spell_id'] = None
        df['hot_dry_spell_position'] = None
        df['hot_dry_spell_length'] = None
        return df, pd.DataFrame(columns=[
            'spell_id', 'station_id', 'growing_season_year',
            'start_date', 'end_date', 'duration_days'])

    hot['date_dt'] = pd.to_datetime(hot['date'])
    hot = hot.sort_values(['station_id', 'date_dt']).reset_index(drop=True)
    hot['gap_days'] = hot.groupby('station_id')['date_dt'].diff().dt.days
    hot['new_run'] = hot['gap_days'].isna() | (hot['gap_days'] > 1)
    hot['run_id'] = hot.groupby('station_id')['new_run'].cumsum()
    hot['spell_id'] = (
        hot['station_id'] + '_S' +
        hot.groupby(['station_id', 'run_id']).ngroup().astype(str).str.zfill(4)
    )
    hot['position'] = hot.groupby('spell_id').cumcount() + 1
    hot['length'] = hot.groupby('spell_id')['date'].transform('size')

    spells = (
        hot.groupby('spell_id')
           .agg(station_id=('station_id', 'first'),
                growing_season_year=('growing_season_year', 'first'),
                start_date=('date', 'min'),
                end_date=('date', 'max'),
                duration_days=('date', 'size'))
           .reset_index()
    )
    annot = hot[['station_id', 'date', 'spell_id', 'position', 'length']]
    df = df.merge(annot, on=['station_id', 'date'], how='left')
    df = df.rename(columns={
        'spell_id': 'hot_dry_spell_id',
        'position': 'hot_dry_spell_position',
        'length': 'hot_dry_spell_length',
    })
    print(f'Spells detected: {len(spells):,}')
    return df, spells


# ------------------------ combined two stations ----------------------------
def combine_stations(daily):
    st1, st2 = STATIONS
    sub = daily[['date', 'station_id', 'is_confirmed_precip', 'is_confirmed_temp',
                 'wet_day', 'dry_day', 'heavy_precip_day', 'tmax_c']].copy()
    sub = sub[sub['station_id'].isin([st1, st2])]

    piv = {}
    for col in ['is_confirmed_precip', 'is_confirmed_temp', 'wet_day', 'dry_day',
                'heavy_precip_day', 'tmax_c']:
        p = sub.pivot_table(index='date', columns='station_id',
                            values=col, aggfunc='first')
        for s in [st1, st2]:
            if s not in p.columns:
                p[s] = pd.NA
        piv[col] = p

    both = pd.DataFrame(index=piv['wet_day'].index)
    both['both_confirmed_precip'] = (
        piv['is_confirmed_precip'][st1].fillna(False) &
        piv['is_confirmed_precip'][st2].fillna(False)
    )
    both['both_confirmed_temp'] = (
        piv['is_confirmed_temp'][st1].fillna(False) &
        piv['is_confirmed_temp'][st2].fillna(False)
    )
    both['both_wet'] = (
        both['both_confirmed_precip'] &
        piv['wet_day'][st1].fillna(False) &
        piv['wet_day'][st2].fillna(False)
    )
    both['both_dry'] = (
        both['both_confirmed_precip'] &
        piv['dry_day'][st1].fillna(False) &
        piv['dry_day'][st2].fillna(False)
    )
    both['both_heavy_precip'] = (
        both['both_confirmed_precip'] &
        piv['heavy_precip_day'][st1].fillna(False) &
        piv['heavy_precip_day'][st2].fillna(False)
    )
    both['mixed_wet_dry'] = (
        both['both_confirmed_precip'] & (
            (piv['wet_day'][st1].fillna(False) &
             piv['dry_day'][st2].fillna(False)) |
            (piv['dry_day'][st1].fillna(False) &
             piv['wet_day'][st2].fillna(False))
        )
    )
    both['both_tmax_ge_30'] = (
        both['both_confirmed_temp'] &
        (piv['tmax_c'][st1].fillna(-1) >= 30) &
        (piv['tmax_c'][st2].fillna(-1) >= 30)
    )
    return both.reset_index()


# ---------------------- CQ2.2 December evening -----------------------------
def december_evening(df):
    t = df[df['series_code'] == TEMP_SERIES].copy()
    evening_hours = [17, 18, 19, 20, 21]

    dec = t[(t['month'] == 12) & (t['hour'].isin(evening_hours))]
    sel = dec[dec['minute'] == 0].copy()

    sel['is_below_zero'] = sel['value'] < 0
    sel['station_name'] = sel['station_id'].map(STATION_NAME)
    out = sel[['station_id', 'station_name', 'date', 'hour',
               'value', 'is_below_zero']].sort_values(
        ['station_id', 'date', 'hour']).reset_index(drop=True)
    out['date'] = out['date'].astype(str)

    n_expected = dec[['station_id', 'date', 'hour']].drop_duplicates().shape[0]
    n_have = sel[['station_id', 'date', 'hour']].drop_duplicates().shape[0]
    n_missing = n_expected - n_have
    print(f'\nDecember evening on-the-hour readings: {len(out):,} rows; '
          f'{n_missing:,} expected hours had no minute==0 reading')
    return out


# --------------------------------- main ------------------------------------
def main():
    df = load_subdaily()
    precip_daily = aggregate_precip(df)
    temp_daily   = aggregate_temp(df)

    daily = combine(precip_daily, temp_daily)
    daily, spells = detect_spells(daily)

    cols = [
        'station_id', 'station_name', 'date', 'year', 'month',
        'growing_season_year', 'in_growing_season',
        'precip_total_mm', 'valid_precip_hours', 'is_confirmed_precip',
        'tmin_c', 'tmax_c', 'valid_temp_hours', 'is_confirmed_temp',
        'is_confirmed_both',
        'wet_day', 'dry_day', 'heavy_precip_day', 'hot_dry_day', 'frost_day',
        'hot_dry_spell_id', 'hot_dry_spell_position', 'hot_dry_spell_length',
    ]
    daily = daily[cols].sort_values(['station_id', 'date']).reset_index(drop=True)
    daily.to_csv(OUT_DAILY, index=False)
    print(f'\nWrote {len(daily):,} daily rows -> {OUT_DAILY}')

    spells = spells.sort_values(['station_id', 'start_date']).reset_index(drop=True)
    spells.to_csv(OUT_SPELLS, index=False)
    print(f'Wrote {len(spells):,} spell rows -> {OUT_SPELLS}')

    both = combine_stations(daily)
    both.to_csv(OUT_BOTH, index=False)
    print(f'Wrote {len(both):,} combined rows -> {OUT_BOTH}')

    dec = december_evening(df)
    dec.to_csv(OUT_DEC_EVE, index=False)
    print(f'Wrote {len(dec):,} Dec evening rows -> {OUT_DEC_EVE}')

    # Sanity summary
    print('\nDay class counts per station:')
    print(daily.groupby('station_id')[
        ['wet_day', 'dry_day', 'heavy_precip_day', 'hot_dry_day', 'frost_day']
    ].sum().to_string())
    print('\nCombined two-station flags:')
    print(both[['both_wet', 'both_dry', 'both_heavy_precip',
                'mixed_wet_dry', 'both_tmax_ge_30']].sum().to_string())
    if not spells.empty:
        longest = (spells.sort_values('duration_days', ascending=False)
                        .groupby('station_id').first().reset_index())
        print('\nLongest spells per station:')
        print(longest[['station_id', 'growing_season_year', 'start_date',
                       'end_date', 'duration_days']].to_string(index=False))


if __name__ == '__main__':
    main()
