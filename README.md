# kupa-prices

Prices and promotions of four supermarket branches in Jerusalem, taken from the files that the chains publish by law.

- `update.py` runs three times a day in GitHub Actions and writes one JSON file per branch to the `data` branch.
- A file that is broken, older, of another store, or very different from the previous one does not replace it.
- `history/` on the `data` branch keeps the price of each product, one row for each day that it changed.
- `status.json` on the `data` branch says what happened in the last run.
- `images.py` runs once a week and writes `images.json` to the `images` branch: which barcodes have a free picture in Open Food Facts and its sister projects. Only file names are kept, not the pictures. The pictures are [CC BY-SA](https://creativecommons.org/licenses/by-sa/3.0/), and the database is under the [ODbL](https://opendatacommons.org/licenses/odbl/1-0/).
- Tests: `python -m unittest`

The prices are a snapshot and may differ from the price at the till. This is not an official source of any chain.
