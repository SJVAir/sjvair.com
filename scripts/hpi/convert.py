"""Convert the published HPI 3.0 workbooks into SJV-only CSVs.

Usage: convert.py <hpi_3_complete_file.xlsx> <hpi3_xwalked_complete_file_2020tracts.xlsx> <out_dir>

Runs outside Django, so the county list is a hard-coded copy of
settings.SJVAIR_COUNTIES.
"""
import sys
from pathlib import Path

import pandas as pd

COUNTIES = ['Fresno', 'Kern', 'Kings', 'Madera', 'Merced', 'San Joaquin', 'Stanislaus', 'Tulare']


def convert(path, sheet, out_path):
    df = pd.read_excel(path, sheet_name=sheet, dtype={'GEO_ID': str})
    df = df.drop(columns=['notes'], errors='ignore')
    df = df[df['county'].isin(COUNTIES)].copy()
    df['version'] = df['version'].map(
        lambda v: v.strftime('%Y-%m-%d') if hasattr(v, 'strftime') else str(v)[:10]
    )
    df.to_csv(out_path, index=False)
    return len(df)


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 2
    file_2010, file_2020, out_dir = argv[1], argv[2], Path(argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"2010: {convert(file_2010, 'HPI 3', out_dir / 'hpi3-2010.csv')} rows")
    print(f"2020: {convert(file_2020, 'HPI 3.0 Data', out_dir / 'hpi3-2020.csv')} rows")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
