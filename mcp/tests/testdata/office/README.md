# Real documents for the readers (RT-6.23 step 5)

`test_office_files.py` reads them. Each is as its program wrote it.

| File | Written by | Source |
|---|---|---|
| `libreoffice.*` | LibreOffice 26.8 | made for these tests |
| `word.docx` | Microsoft Word 12 | [Apache POI](https://github.com/apache/poi), `test-data/document/table_footnotes.docx`, Apache License 2.0 |
| `excel.xlsx` | Microsoft Excel 12 | Apache POI, `test-data/spreadsheet/TwoSheetsOneHidden.xlsx`, Apache License 2.0 |
| `powerpoint.pptx` | PowerPoint for Mac 14 | [python-pptx](https://github.com/scanny/python-pptx), `features/steps/test_files/sld-notes.pptx`, MIT License, Copyright (c) 2013 Steve Canny |
