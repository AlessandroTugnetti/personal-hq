# Utilities Dashboard

A self-hosted browser app for Leneda electricity and gas, utility bills, vehicle records, and optional Starlink history. It includes usage comparisons, heatmaps, charts, and CSV exports. The [al-folio project site](https://alessandrotugnetti.github.io/utilities-dashboard/) carries the setup guide and remembers your private dashboard address in your browser. Each installation stores its credentials and records on its own host.

## Install

Clone this repository on the host that will store the records. Create a local configuration from the example.

```sh
cd ~
git clone https://github.com/AlessandroTugnetti/utilities-dashboard.git
cd utilities-dashboard
cp .env.example .env
chmod 600 .env
mkdir -p data logs
```

**macOS with Python 3.14.** Install the dashboard as a login service once. Keep the checkout and its data in locations the background service can access. For example, use `~/utilities-dashboard` for the checkout and `~/Library/Application Support/Utilities Dashboard` for a separate data directory. macOS privacy controls can block a background service from reading Desktop or Documents. Open [the local dashboard](http://127.0.0.1:8501/) in your browser after installation. The service starts when you sign in and restarts after a crash.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python scripts/dashboard_service.py install
```

Run the last command again to restart after configuration changes. Use `uninstall` to remove the login service. To run a session manually with Python on another system, use `.venv/bin/python -m app.dashboard`.

**Docker Compose.** Set `DASHBOARD_UID` and `DASHBOARD_GID` in `.env` to your host user and group IDs if they differ from 1000. Run `docker compose up -d --build` and open [the local dashboard](http://127.0.0.1:8501/). Compose publishes the app on loopback. Run `docker compose up -d` after configuration changes.

## Add records

| Module | Setup |
| --- | --- |
| Leneda | In `.env`, set `LENEDA_API_KEY`, `LENEDA_ENERGY_ID`, and the metering point for electricity and/or gas. Set `LENEDA_COMPANY_ID` when needed. The example lists the default time zone, start date, and gas OBIS codes. Restart the dashboard and click **Refresh readings**. |
| Invoices | Open **Bills** and select an electricity, energy-sharing, or gas PDF. The parsers cover specific text-based invoice layouts. A scanned invoice may need OCR and a different layout may need a new parser. |
| Vehicle | Open **Vehicle** to log refueling and maintenance or update task completion. Import an existing profile, history, or plan using the CSV importer below. |
| Starlink | On the monitored connection, install `requirements-starlink.lock` in a separate environment and run `scripts/starlink_monitor.py`. The bundled installer in `scripts/starlink_service.py` uses macOS launchd. The dashboard reads stored dish, router, and probe history and can record an interruption note. |

### Import existing records

Keep your files in a private directory. The vehicle importer recognizes the `Dim*.csv` and `Fact*.csv` files in [the schema map](pipelines/process_c3.py). Dates in `DateKey` use `YYYYMMDD`.

For example, `DimVehicle.csv` accepts `VehicleKey,VIN,Make,Model,FirstRegistrationDate`. `FactFueling.csv` accepts `FuelKey,DateKey,VehicleKey,OdometerKM,Liters,TotalCost,StationBrand`. Use the same `VehicleKey` in both files.

```sh
.venv/bin/python -m pipelines.process_c3 /absolute/path/to/private-csv-directory
```

This importer replaces the vehicle ledger. Back it up first if it exists. Stop the dashboard while running an offline importer or migrating ledgers, and run one dashboard writer per data directory.

To migrate a compatible installation, back up its private `data/`, preserve the relative paths in [the data-path map](config/paths.py), and copy the records privately. For a native install, you can alternatively set `UTILITIES_DATA_DIR` in the new configuration to the absolute path of your existing private data directory. To use a different data directory with Compose, change the host side of the data volume mount. Configure credentials privately and compare the record counts and totals before switching over.

## Open it remotely with your account

On the host, sign in to [Tailscale](https://tailscale.com/docs/install). Sign your other devices in to the same private network. The host must be online for those devices to reach the dashboard.

1. Set `UTILITIES_REMOTE_HOST` in `.env` to the device's full `.ts.net` hostname. Set `UTILITIES_OWNER_LOGIN` to the exact login identity reported by Tailscale. Restart the dashboard. With these settings the dashboard requires the configured identity on each data, page, and asset request, including on the host.
2. Run `tailscale serve --bg http://127.0.0.1:8501` on the host. Leave the dashboard port on loopback and use [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) for private access. Keep Funnel disabled for this service.
3. Visit the private HTTPS address from an approved device. Check that an outside device and any other accounts on your network cannot open the app or export records.
4. Save the HTTPS address on the [project site](https://alessandrotugnetti.github.io/utilities-dashboard/). Open **Open my dashboard** on subsequent visits. Each browser remembers its own address.

Keep `.env`, data, local logs, and exports private. The static publisher builds only `website/`.

## Development checks

```sh
.venv/bin/python -B -m pytest -q -p no:cacheprovider pipelines tests
```
