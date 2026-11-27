---
layout: project
title: Utilities Dashboard
description: Monitor Leneda consumption, utility bills, and vehicle records from one private dashboard.
---

## What you can track

- **Electricity and gas** from Leneda, with period comparisons, heatmaps, and CSV exports.
- **Utility bills** from supported electricity, gas, and energy-sharing PDFs.
- **Vehicle records** including fuel, mileage, maintenance, and tyre details.
- **Starlink** connection statistics from an optional local collector.

[View the source and setup guide](https://github.com/AlessandroTugnetti/utilities-dashboard#readme)

## Open your dashboard

Use the HTTPS address of your own authenticated deployment. This page remembers only the address in this browser.

<form id="dashboard-form">
  <label for="dashboard-url">Private dashboard URL</label>
  <input id="dashboard-url" type="url" disabled placeholder="https://dashboard.example.com" required autocomplete="url">
  <button type="submit" disabled>Open my dashboard</button>
  <button id="forget-dashboard" type="button" hidden>Forget saved URL</button>
  <p id="dashboard-message" role="status"></p>
</form>

<noscript>Open your private dashboard directly when JavaScript is disabled.</noscript>

<script src="{{ '/dashboard.js' | relative_url }}" defer></script>
