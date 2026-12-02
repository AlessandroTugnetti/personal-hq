# Personal HQ

A self-hosted browser app for electricity and gas, utility bills, vehicle records, investments, household budgeting, and income from payslips. Each installation stores its credentials and records on its own host. [Personal HQ project site](https://alessandrotugnetti.github.io/personal-hq/)

## Install

Use Python 3.14 and clone the repository into the folder where you want to keep Personal HQ. The app keeps its environment in `.venv/`, credentials in `.env`, and private records and browser authorization in `data/` by default. Create `.env` only when you need local configuration.

```sh
git clone https://github.com/AlessandroTugnetti/personal-hq.git "Personal HQ"
cd "Personal HQ"
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python scripts/dashboard_service.py run
```

Keep that terminal open while using the app. In another terminal in the same folder, authorize the browser once.

```sh
.venv/bin/python scripts/dashboard_service.py open
```

Open **Open my dashboard** on the [project site](https://alessandrotugnetti.github.io/personal-hq/) or bookmark the [local dashboard](http://127.0.0.1:8501/). It works on the computer where the app runs. The public page has no connection to your private data.

Under **Utilities**, choose **Electricity** or **Gas** to see contract identifiers, meter readings and the full bill history together. Click **Day**, **Month**, or **Year** to open its chart. Electricity shows the 3 kW power threshold as a reference on a separate axis. **Refresh readings** shows the current stage of the local import.

The card total includes all readings through the latest local meter timestamp. The year-over-year percentage and paired chart use only local calendar intervals measured in both years. Unpaired intervals such as February 29 are excluded from the comparison. A missing or zero baseline has no percentage. Gas uses kWh where available at the latest reading, otherwise it uses one measured volume unit.

Each card ranks up to three historical consumption peaks. The day card compares hours on the same weekday and in the same calendar month. The month card compares dates within that month across years. The year card ranks months by average daily usage. The rankings use well-covered periods and give measurements from two years earlier half the weight.

The dashboard uses styles from [Gentelella v4.2.2](https://github.com/ColorlibHQ/gentelella/tree/v4.2.2) and interactive [Apache ECharts](https://echarts.apache.org/) charts. The browser loads the chart bundle from the local app when needed. To rebuild the bundled chart assets, run `npm --prefix assets/echarts ci` and `npm --prefix assets/echarts run build`.

To update, stop the app, run `git pull --ff-only` and reinstall from `requirements.lock`, then start it again. Keep the same data directory and browser address to retain browser authorization. To configure Leneda, run `(umask 077; cp -n .env.example .env)` and edit `.env` locally.

### Start at sign-in on macOS

Stop any foreground dashboard and run `.venv/bin/python scripts/dashboard_service.py install` once. Use `install --no-open` if you have already authorized your browser. The installer checks that the app is responding. Then open [the local address](http://127.0.0.1:8501/) in Chrome without a Terminal window. The macOS registration is in `~/Library/LaunchAgents` and the logs are in `logs/` inside the checkout. If your data directory is set via `UTILITIES_DATA_DIR` in your shell, the service retains that path. macOS privacy controls can prevent a background service from accessing Desktop or Documents. Run `install` again to restart it after updates, or use `uninstall` before moving the checkout.

Use a private browser profile in your operating system account. To revoke all browser authorizations, stop the app, remove `.dashboard-owner` inside the data directory, start the app again and run `open`. Treat this file like a credential when backing up.

## Income

Income shows monthly pay trends, payroll components and annual totals in charts.
Select a payslip month to compare its earnings, deductions and adjustments.
Month-over-month changes require consecutive statements. Year-over-year net-pay
changes compare matching months. Certificate tiles report the difference between
each available certificate and the sum of 12 monthly statements.

Import PDFs locally from the applicable payroll layout:

```bash
.venv/bin/python -B pipelines/process_payslips.py /path/to/payslips
```

The importer writes `data/income/ledger.json` in the configured local data directory.
It verifies gross, net and paid balances to the cent before replacing the ledger,
skips identical PDFs, and flags conflicting monthly statements for review. Keep
the original PDFs for future imports. Import the complete source collection to
rebuild the history. The ledger contains payroll values and local filenames and
belongs outside Git. Income is served through the dashboard’s existing local
owner authorization.

## Timeline dates

Supplier changes appear on utility charts, including shared electricity. A bill
with explicit provider metadata supplies the first billed period for a new
provider. Confirmed contract dates or private records can be stored in
`data/timeline.json`. The top-level keys are `electricity`, `gas`, `investments`,
`income`, and `vehicle`. Each holds a list of objects with `date` (`YYYY-MM-DD`
or `YYYY-MM` when only the month is known), `label`, and an optional `note`.
The app also marks the first documented records for Copernico SIM and Spuerkeess
S-Pension. **Timeline dates** under a chart shows the source or precision when
provided.

## Add records

| Module | Setup |
| --- | --- |
| Leneda | In `.env`, set `LENEDA_API_KEY`, `LENEDA_ENERGY_ID`, and the metering point for electricity and/or gas. Set `LENEDA_COMPANY_ID` when needed. The example lists the default time zone, start date, and gas OBIS codes. Restart the dashboard and click **Refresh readings**. |
| Invoices | Open the corresponding meter under **Utilities** and select a PDF invoice. The parsers cover specific text-based invoice layouts. A scanned invoice may need OCR and a different layout may need a new parser. |
| Vehicle | Open **Vehicle** to log refueling and maintenance or update task completion. Import an existing profile, history, or plan using the CSV importer below. |
| Investments | Use **Overview** for reported values and cash movements by provider. The provider tabs import statements and show fund performance. |
| Budget | Import bank statements or transaction CSVs and view monthly cash flow. |

The Vehicle screen includes charts, vehicle parts and open tasks. In **Fueling history**, choose litres, amount paid or price per litre. New refueling entries update the average days between refuels, refuels per month and estimated consumption from recorded litres and odometer readings. Part details open in a dialog. Tasks display their effective due month and odometer when known. The expired technical inspection shows its full recorded date, and each CT pre-check includes a preparation checklist. The dashboard estimates when mileage thresholds will be reached from up to six recent fueling dates. Calendar-only deadlines keep their original dates. Tasks governed by both triggers use whichever comes first. Checking a task records its completion in the local ledger. Vehicle purchase amounts are excluded from maintenance and running costs.

Parts appear when a brand and model are recorded. The app reads tyre fitment from `c3/current_tyres.json` inside the private data directory, using entries in the `tyres` array with `Position`, `Brand`, `Model`, and optional fields such as `Size`. To add other components, create `c3/current_parts.json` in the same directory with records like the following. Use `light`, `battery`, `filter` or `tyre` for a matching icon.

```json
[{"name": "Air filter", "brand": "Example", "model": "AF-100", "icon": "filter", "details": {"Specification": "Example specification"}}]
```

### Import existing records

Keep your files in a private directory. The vehicle importer recognizes the `Dim*.csv` and `Fact*.csv` files in [the schema map](pipelines/process_c3.py). Dates in `DateKey` use `YYYYMMDD`.

For example, `DimVehicle.csv` accepts `VehicleKey,VIN,Make,Model,FirstRegistrationDate`. `FactFueling.csv` accepts `FuelKey,DateKey,VehicleKey,OdometerKM,Liters,TotalCost,StationBrand`. Use the same `VehicleKey` in both files.

```sh
.venv/bin/python -m pipelines.process_c3 /absolute/path/to/private-csv-directory
```

This importer replaces the vehicle ledger. Back it up first if it exists. Stop the dashboard while running an offline importer or migrating ledgers, and run one dashboard writer per data directory.

### Copernico SIM and fund performance

In **Investments → Copernico SIM**, import a text-based Copernico *Estratto conto* that lists current positions. The dashboard uses the most recent statement date for holdings and value. With two or more statement dates it also charts the recorded total over time. *Modulo Unico Fondi* forms appear under **Order requests**. Recommendations and MiFID profiles do not create ledger entries. Reimporting identical statements or request forms is safe.

Expand **Statement history** for reported portfolio values and Copernico contributions and withdrawals from the bank ledger. Values use statement dates and bank movements use booking dates. Each fund has its own NAV. Estimating a portfolio value between statements requires executed movements with dates, share classes and units, plus NAVs and exchange rates for those dates.

In **Import NAV history**, upload a UTF-8 CSV with columns `isin,date,nav,currency` and optionally `source` for the price provider's URL. Use dates in `YYYY-MM-DD`, decimal points, and the exact share class and its three-letter quote currency. Each line on the chart starts at 0% on the first available quote on or after the subscription date. This measures the fund's NAV change in its quote currency, excluding investor cash flows, personal fees, and currency conversion. The holdings table shows the quote date range.

### Spuerkeess S-Pension

In **Investments → Pension plan**, import a text-based Spuerkeess *Extrait S-Pension* PDF for one contract invested in LUX-PENSION 100%. A bundle can contain several statements. The importer skips unrelated pages and deduplicates statements by date. The dashboard charts the reported contract value and the change in EUR unit price from the earliest imported statement. The documented contribution total covers the imported statements. The statement history shows the dates and amounts behind the charts.

Both providers' imports and price history stay in `investments/portfolio.sqlite3` under the private data directory. The app copies the extracted values only, leaving the original PDFs with you. NAV updates are file imports, with no account connection or online price service required.

**Investments → Overview** sums the latest reported balance of each source and shows each statement date. The cash flow chart uses pension contributions and bank transactions categorized as investment movements. A pension bank debit is matched once against an equal pension statement contribution within seven days. A bank debit increases invested capital and a bank credit reduces it. The chart tracks recorded cash flows separately from gains, losses, and order requests.

### Budget

Budget opens on the latest calendar year available for the selected view. Choose a year or month in **Period**. **All accounts** ends at the earliest of the latest statement dates across accounts. For example, an account through October and an account through November give a combined view through October. This cutoff applies to the period selector, totals, comparisons, averages, and charts. Each individual account goes through its own latest imported date. The annual arrows and category chart compare dates covered in both years for each account. When coverage changes the amounts, the arrows show the amounts actually compared.

Import text-based EUR current-account statements from Spuerkeess, BGL BNP Paribas, or N26 in **Budget**. Spuerkeess and BGL accept statement bundles and continuation pages. The BGL importer skips separate debit and credit notices. For N26, use the English **Account Activity** PDF with its balance summary. Each statement must reconcile to its opening and closing balances before any transactions are saved. Identical reimports are skipped.

Bank-confirmed subscriptions and redemptions without a dedicated provider tab can appear under **Other funds** in Investments Overview. These cash movements are shown separately from the latest reported portfolio value.

For other accounts, import a UTF-8 CSV with `account,date,description,amount`. Use a stable account label, ISO dates such as `2026-10-31`, and signed EUR amounts with a decimal point. Positive amounts are credits and negative amounts are debits. An optional `currency` column must contain `EUR`. Use one export format per account for overlapping periods so differences in bank descriptions do not create duplicates.

Choose **All accounts · Personal budget** for your income, expenses, net cash flow, and the expenses-to-income ratio. Account transfers are excluded. All accounts default to a 100% personal share. For joint accounts, set the percentages in the optional `budget/shares.json` in your private data directory. Use an `accounts` map keyed by ledger account ID and an optional `transactions` map keyed by ledger transaction ID. Values are whole percentages from 0 to 100. A transaction entry overrides its account's default share. Account IDs and transaction IDs are in the `id` columns of the private ledger's `accounts` and `transactions` tables. For example:

```json
{"accounts": {"example-joint-account-id": 50}, "transactions": {"example-personal-purchase-id": 100}}
```

Choose one account to see its recorded activity. Income includes incoming account transfers. Outgoing transfers reduce net cash flow and are excluded from expenses. A period with zero income has no ratio.

**Monthly cash flow** plots income and expenses for the selected year and the previous year on one euro axis. Bold solid lines show the selected year and dashed lines show the previous year through the same month. A partial statement month may show a partial total. Missing statements leave gaps in the monthly and daily charts. Budget totals exclude current investment capital flows, rental deposits, personal loan cash flows and matched purchases made on behalf of others. Legacy investment movements can be tracked in Budget independently of the current portfolio. Uncategorized transactions are provisionally included. Transactions and their categories are stored in the private ledger at `budget/ledger.sqlite3`.

In the annual Budget view, select **Year total** or **Monthly average** for the income and expense categories. Averages divide by the number of complete statement months, including months with zero activity in a category. With multiple accounts, a month must be complete for every account active by that month. The arrows use the same months and accounts in both years. Hover over a wheel segment or category row to highlight its amount. Click either to open the transactions behind the figure, including both bank and Budget amounts when a personal share applies.

The monthly tiles and **Expenses by category** compare the selected month with the same month one year earlier. If either month has partial coverage, the arrows use only calendar days covered in both years for every selected account. The labels show the amounts actually compared when they differ from the displayed monthly totals. Each category keeps its color across account views and charts. The arrow shows the direction of change. Green indicates higher income or net, lower expenses, or a lower share of income spent. Red indicates the reverse and gray indicates no change. Categories with no prior expense are marked **New** when a percentage change cannot be calculated. Year-to-date averages use months from January through the selected month with full coverage across those accounts. The prior-year average uses the same months when their coverage is complete. All-time totals run from the first imported date through the cutoff for the selected account view, independently of the selected period. They exclude the opening account balance.

Confirmed counterparty rules in the private ledger apply to past and future entries for that account and payment direction. Transfer rules match the full normalized sender or recipient name. Merchant rules match the full statement description. Both ignore the payment memo and bank reference. Individual category overrides take precedence. A pending reconciliation flag keeps movements available for review when the other account's statements arrive. Bank credits marked as possible S-Pension movements are held out of Budget income and investment cash flows while their source is checked.

To migrate a compatible installation, back up its private `data/`, preserve the relative paths in [the data-path map](config/paths.py), and copy the records privately. You can alternatively set `UTILITIES_DATA_DIR` in the new configuration to the absolute path of your existing private data directory. Configure credentials privately and compare the record counts and totals before switching over.

## Development checks

```sh
.venv/bin/python -B -m pytest -q -p no:cacheprovider pipelines tests
```
