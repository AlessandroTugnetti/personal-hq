# Personal HQ

A self-hosted browser app for Leneda electricity and gas, utility bills, and vehicle records. It includes year-over-year consumption cards, invoice imports, and CSV exports. The [al-folio project site](https://alessandrotugnetti.github.io/personal-hq/) carries the setup guide and opens the dashboard running on your computer. Each installation stores its credentials and records on its own host.

## Install

Clone this repository on the host that will store the records. Create a local configuration from the example.

```sh
cd ~
git clone https://github.com/AlessandroTugnetti/personal-hq.git
cd personal-hq
cp .env.example .env
chmod 600 .env
mkdir -p data logs
```

**macOS with Python 3.14.** Install the dashboard as a login service once. Keep the checkout and its data in locations the background service can access. For example, use `~/personal-hq` for the checkout and `~/Library/Application Support/Personal HQ` for a separate data directory. macOS privacy controls can block a background service from reading Desktop or Documents. Installation opens and authorizes the default browser. The service starts when you sign in and restarts after a crash.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python scripts/dashboard_service.py install
```

Open **Open my dashboard** on the [project site](https://alessandrotugnetti.github.io/personal-hq/) or bookmark the [local dashboard](http://127.0.0.1:8501/). It works on the computer where the app runs. The public page has no connection to your private data.

Under **Utilities**, choose Electricity or Gas, then switch between **Consumption** and **Bills**. Click **Day**, **Month**, or **Year** to open the corresponding chart. The charts group consumption by hour, day, or month respectively. A red up arrow means higher consumption and a green down arrow means lower consumption.

Totals are based on recorded intervals through the latest meter reading, shown in the configured time zone (Europe/Luxembourg by default). Comparisons use the same calendar cutoff last year. February 29 has no prior-year daily match when the prior year was a common year. A missing or zero baseline has no percentage. The cards flag differences in reading coverage. Gas uses kWh where available at the latest reading, otherwise it uses measured volume in a single unit for both years.

The dashboard uses styles from [Gentelella v4.2.2](https://github.com/ColorlibHQ/gentelella/tree/v4.2.2) and interactive [Apache ECharts](https://echarts.apache.org/) charts. The browser loads the chart bundle from the local app when needed. To rebuild the bundled chart assets, run `npm --prefix assets/echarts ci` and `npm --prefix assets/echarts run build`.

Existing installations can update in place using their original checkout and data folders. Keep using the same browser address to retain existing authorization.

Run the install command again to restart after configuration changes. Use `open` in place of `install` to authorize the current default browser again, or `uninstall` to remove the login service. On another operating system, start `.venv/bin/python -m app.dashboard` and run `.venv/bin/python -m app.owner_access` once to authorize the browser.

Use a private browser profile in your operating system account. If you need to revoke all browser authorizations, stop the service, remove the private `.dashboard-owner` file inside the data directory, and reinstall the service to generate a new key. Treat this file like a credential when backing up.

## Add records

| Module | Setup |
| --- | --- |
| Leneda | In `.env`, set `LENEDA_API_KEY`, `LENEDA_ENERGY_ID`, and the metering point for electricity and/or gas. Set `LENEDA_COMPANY_ID` when needed. The example lists the default time zone, start date, and gas OBIS codes. Restart the dashboard and click **Refresh readings**. |
| Invoices | Open **Bills** and select an electricity, energy-sharing, or gas PDF. The parsers cover specific text-based invoice layouts. A scanned invoice may need OCR and a different layout may need a new parser. |
| Vehicle | Open **Vehicle** to log refueling and maintenance or update task completion. Import an existing profile, history, or plan using the CSV importer below. |

### Import existing records

Keep your files in a private directory. The vehicle importer recognizes the `Dim*.csv` and `Fact*.csv` files in [the schema map](pipelines/process_c3.py). Dates in `DateKey` use `YYYYMMDD`.

For example, `DimVehicle.csv` accepts `VehicleKey,VIN,Make,Model,FirstRegistrationDate`. `FactFueling.csv` accepts `FuelKey,DateKey,VehicleKey,OdometerKM,Liters,TotalCost,StationBrand`. Use the same `VehicleKey` in both files.

```sh
.venv/bin/python -m pipelines.process_c3 /absolute/path/to/private-csv-directory
```

This importer replaces the vehicle ledger. Back it up first if it exists. Stop the dashboard while running an offline importer or migrating ledgers, and run one dashboard writer per data directory.

To migrate a compatible installation, back up its private `data/`, preserve the relative paths in [the data-path map](config/paths.py), and copy the records privately. You can alternatively set `UTILITIES_DATA_DIR` in the new configuration to the absolute path of your existing private data directory. Configure credentials privately and compare the record counts and totals before switching over.

## Development checks

```sh
.venv/bin/python -B -m pytest -q -p no:cacheprovider pipelines tests
```
