# California Healthy Places Index (HPI) 3.0, San Joaquin Valley extract

Source: Public Health Alliance of Southern California, California Healthy Places Index 3.0 (https://www.healthyplacesindex.org/).

| File | Source workbook | Sheet | Tract vintage | Source `version` | Rows |
|---|---|---|---|---|---|
| `hpi3-2010.csv` | `hpi_3_complete_file.xlsx` | `HPI 3` | 2010 census tracts | 2022-02-10 | 760 |
| `hpi3-2020.csv` | `hpi3_xwalked_complete_file_2020tracts.xlsx` | `HPI 3.0 Data` | 2020 census tracts (crosswalked) | 2025-01-06 | 978 |

Filtered to the eight SJV counties (Fresno, Kern, Kings, Madera, Merced, San Joaquin, Stanislaus, Tulare). Source column names are unchanged except that the `notes` column (the copyright text below, which the workbooks carry on one Alameda tract row) is dropped. `GEO_ID` is the string as published (10 digits for 2010 tracts, 11 digits with a leading zero for 2020 tracts) and `version` is `YYYY-MM-DD`.

Regenerate with:

```bash
uv run --quiet --with pandas --with openpyxl python -I scripts/hpi/convert.py \
  ~/Downloads/hpi_3_complete_file.xlsx ~/Downloads/hpi3_xwalked_complete_file_2020tracts.xlsx datafiles/hpi
```

## License

Noncommercial use only, with proper attribution to the Public Health Alliance of Southern California (see the copyright text below).

## Attribution

Attribution language for use of HPI data (`Attribution Language` / `README` sheet):

> Bodenreider C, Damicis A, Delaney T, et al. California Healthy Places Index 3.0. Public Health Alliance of Southern California; 2022. Technical report. Accessed [month day, year]. https://files.healthyplacesindex.org/CA_HPI_3_Technical_Report.pdf

Attribution language for reproducing images from the HPI map (please notify AskHPI@thepublichealthalliance.org to receive permission to reproduce in a journal article or print publication):

> From the California Healthy Places Index (HPI), Public Health Alliance of Southern California (data) and Axis Maps (visualization), 2022 (https://map.healthyplacesindex.org/). Copyright 2022 by Public Health Alliance of Southern California. Reprinted with permission.

## Copyright (`notes` cell, 2020 workbook)

(c) Copyright 2024 Public Health Alliance of Southern California. All rights reserved. HPI, HEALTHY PLACES INDEX, and the PUBLIC HEALTH ALLIANCE OF SOUTHERN CALIFORNIA names and logos are trademarks or registered trademarks of Public Health Alliance of Southern California, fiscally administered by the Public Health Institute. Other product and company names and logos referenced herein are the trademarks of their respective owners.
Use, reproduction and distribution of HPI and associated materials is for noncommercial purposes only, and should include proper attribution to the Public Health Alliance of Southern California, including copyright and trademark logos. Use of this material does not imply endorsement by the Public Health Alliance of Southern California.
The Public Health Alliance of Southern California does not represent or guarantee the accuracy, completeness, or suitability of the information contained herein, which information is provided as-is without warranties of any kind, including without limitation, the implied warranties of merchantability, fitness for a particular purpose and non-infringement. To the extent permitted under applicable law, under no circumstances shall the Public Health Alliance of Southern California, its fiscal administrator the Public Health Institute, or its affiliates be liable for any consequential, incidental, special, or indirect damages resulting from use of this information.

## Copyright (`notes` cell, 2010 workbook)

Identical wording except "Copyright 2022" (the workbook's line breaks appear as `_x000D_` escapes in the cell; removed here).
