import pandas as pd

INPUT_FILE    = 'data/subdaily.csv'
OUTPUT_FILE   = 'data/meteotrentino_hourly.csv'
VALID_QUALITY = {1, 2, 3}

# Regole di aggregazione per serie (vedi README)
#   10.00  = precipitazione 5-min (mm)      -> somma-, ora completa (12/12)
#   400.00 = temperatura istantanea (°C)    -> media, almeno mezz'ora (>=6/12)
SERIES_RULES = {
    '10.00':  {'func': 'sum',  'min_records': 12},
    '400.00': {'func': 'mean', 'min_records': 1},
}


def aggregate_quality(series: pd.Series):
    """Codice qualità più frequente nell'ora (tra i soli validi 1-3)."""
    m = series.mode()
    return int(m.iloc[0]) if not m.empty else pd.NA


def main():
    df = pd.read_csv(INPUT_FILE, dtype={'series_code': str, 'quality_code': 'Int64'})
    print(f"Righe lette: {len(df)}")

    # 1. Filtro quality_code nei soli valori validi
    df = df[df['quality_code'].isin(VALID_QUALITY)].copy()
    print(f"Righe dopo filtro quality_code in {sorted(VALID_QUALITY)}: {len(df)}")

    # 2. Parsing timestamp (offset fisso +01:00, nessun DST)
    df['timestamp'] = pd.to_datetime(df['timestamp'], utc=False)
    df['hour'] = df['timestamp'].dt.floor('h')

    # 3. Avviso se compaiono serie non configurate
    unknown = set(df['series_code'].unique()) - set(SERIES_RULES)
    if unknown:
        print(f"ATTENZIONE: serie non configurate, uso default "
              f"(mean, min_records=1): {sorted(unknown)}")

    # 4. Conteggio record validi per (stazione, serie, ora)
    df['n_records'] = (
        df.groupby(['station_id', 'series_code', 'hour'])['value']
          .transform('count')
    )

    # 5. Aggregazione serie per serie, applicando la regola specifica
    results = []
    for series_code, group in df.groupby('series_code'):
        rule = SERIES_RULES.get(series_code, {'func': 'mean', 'min_records': 1})
        kept = group[group['n_records'] >= rule['min_records']]

        agg = (
            kept.groupby(['station_id', 'series_code', 'hour'], as_index=False)
                .agg(
                    value=('value', rule['func']),
                    quality_code=('quality_code', aggregate_quality),
                )
        )
        results.append(agg)
        print(f"  {series_code}: {len(agg)} ore aggregate "
              f"(func={rule['func']}, min_records={rule['min_records']})")

    agg = pd.concat(results, ignore_index=True)

    # 6. Timestamp ISO con offset fisso +01:00 (come nell'input)
    agg['timestamp'] = agg['hour'].dt.strftime('%Y-%m-%dT%H:%M:%S+01:00')
    agg = agg.drop(columns=['hour'])

    # 6b. Arrotonda i valori a max 2 decimali (dopo l'aggregazione)
    agg['value'] = agg['value'].round(2)

    # 7. Ordine colonne e sort coerente con il sorgente
    agg = agg[['station_id', 'series_code', 'timestamp', 'value', 'quality_code']]
    agg = agg.sort_values(['station_id', 'series_code', 'timestamp']).reset_index(drop=True)

    # 8. Scrittura
    agg.to_csv(OUTPUT_FILE, index=False)
    print(f"Righe scritte: {len(agg)} -> {OUTPUT_FILE}")


if __name__ == '__main__':
    main()