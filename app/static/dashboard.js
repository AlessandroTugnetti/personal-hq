"use strict";

const byId = (id) => document.getElementById(id);
let current;
let activeParams;
let viewRequest;
let sequence = 0;
let selectedPeriod;
let budgetCategoryBasis = "total";
let controlKey;
let ownerKey;
const ownerStorage = "utilities.owner";
const narrowLayout = window.matchMedia("(max-width: 51rem)");
const navigation = byId("sidebar-toggle");


function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label !== undefined) node.textContent = label;
  if (className) node.className = className;
  return node;
}

function comparisonArrow(difference, magnitude, lowerIsBetter = false) {
  const direction = Math.sign(difference);
  const arrow = direction === 0 ? "→" : direction > 0 ? "↑" : "↓";
  const favorable = lowerIsBetter ? direction < 0 : direction > 0;
  const tone = direction === 0 ? "neutral" : favorable ? "favorable" : "unfavorable";
  const change = element("strong", `${arrow} ${magnitude}`, `comparison-delta ${tone}`);
  const meaning = direction === 0 ? "No change" : `${direction > 0 ? "Increase" : "Decrease"} of ${magnitude} (${tone})`;
  change.setAttribute("aria-label", meaning);
  change.title = meaning;
  return change;
}

function field(name, label, choices, value = "", required = false) {
  const wrapper = element("label", label);
  let input;
  if (typeof choices === "string") {
    input = element("input");
    input.type = choices;
    if (choices === "number") {
      input.min = "0";
      input.step = "any";
    }
    if (choices === "file") input.accept = "application/pdf,.pdf";
  } else {
    input = element("select");
    for (const [key, description] of Object.entries(choices)) {
      const item = element("option", description);
      item.value = key;
      input.append(item);
    }
  }
  input.name = name;
  input.required = required;
  input.value = value ?? "";
  wrapper.append(input);
  return wrapper;
}

function button(label, action) {
  const node = element("button", label, "secondary");
  node.type = "button";
  node.onclick = action;
  return node;
}

function note(message, error = false) {
  byId("notice").textContent = message;
  byId("notice").classList.toggle("error", error);
}

function authorizedRequest(endpoint, init = {}) {
  const headers = new Headers(init.headers);
  headers.set("authorization", `Bearer ${ownerKey}`);
  return fetch(endpoint, {...init, headers});
}

async function api(endpoint, init = {}) {
  const result = await authorizedRequest(endpoint, init);
  const body = result.headers.get("content-type")?.includes("application/json") ? await result.json() : {};
  if (!result.ok) throw new Error(body.error || "The dashboard could not complete this request.");
  return body;
}

function showTiles(container, tiles) {
  container.replaceChildren();
  for (const [label, value] of Object.entries(tiles)) {
    const tile = element("article", undefined, "card stat");
    const info = element("div", undefined, "stat-content");
    info.append(element("span", label, "stat-label"), element("strong", value.value, "stat-value"));
    if (value.detail) info.append(element("span", value.detail, "stat-detail"));
    if (value.comparison) info.append(value.comparison);
    tile.append(info);
    container.append(tile);
  }
}

const utilityTabs = byId("utility-tabs");
for (const tab of utilityTabs.querySelectorAll("button")) {
  tab.onclick = () => {
    if (tab.dataset.kind !== activeParams.get("kind")) openView("utilities", {kind: tab.dataset.kind});
  };
}

const investmentTabs = byId("investment-tabs");
for (const tab of investmentTabs.querySelectorAll("button")) {
  tab.onclick = () => {
    if (tab.dataset.provider !== activeParams.get("provider")) openView("investments", {provider: tab.dataset.provider});
  };
}

function showContracts(contracts, output) {
  if (!contracts.length) return;
  const strip = element("section", undefined, "contract-strip");
  strip.setAttribute("aria-label", "Contract references");
  for (const {label, provider, identifiers} of contracts) {
    const contract = element("div", undefined, "contract");
    contract.append(element("strong", label));
    if (provider) contract.append(element("span", provider, "contract-provider"));
    const list = element("dl");
    for (const [name, value] of identifiers) {
      const item = element("div");
      item.append(element("dt", name), element("dd", value));
      list.append(item);
    }
    if (identifiers.length) contract.append(list);
    strip.append(contract);
  }
  output.append(strip);
}

async function showConsumption(data, output, cancelled) {
  const tiles = element("div", undefined, "tiles consumption-tiles");
  const date = new Date(data.through + "Z");
  const cutoff = new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium", timeStyle: "short", timeZone: "UTC",
  }).format(date);
  const chart = element("div", undefined, "comparison-chart");
  chart.id = "consumption-chart";
  const buttons = [];

  async function select(period) {
    selectedPeriod = period?.period;
    for (const tile of buttons) tile.setAttribute("aria-expanded", String(tile.dataset.period === selectedPeriod));
    chart.hidden = !period;
    chart.setAttribute("aria-busy", String(Boolean(period)));
    try {
      const stale = () => cancelled() || selectedPeriod !== period?.period;
      await renderDashboardCharts(chart, period ? [period.chart] : [], stale);
    } catch {
      if (!cancelled()) note("The consumption chart could not load.", true);
    } finally {
      if (selectedPeriod === period?.period) chart.removeAttribute("aria-busy");
    }
  }

  for (const period of data.periods) {
    const title = period.period[0].toUpperCase() + period.period.slice(1);
    const tile = element("button", undefined, "card consumption-tile");
    tile.type = "button";
    tile.dataset.period = period.period;
    tile.setAttribute("aria-controls", chart.id);
    tile.setAttribute("aria-expanded", "false");
    const total = element("strong", amountFormat.format(period.total), "consumption-total");
    total.append(element("span", data.unit, "consumption-unit"));
    const label = element("span", title, "consumption-label");
    label.append(element("span", "⌄", "tile-open"));
    label.lastChild.setAttribute("aria-hidden", "true");
    const comparison = element("span", undefined, "consumption-comparison");
    if (period.change == null) {
      comparison.textContent = period.previous === 0 ? "Prior year total was zero" : "No comparable reading last year";
    } else {
      const change = Math.abs(period.change);
      const magnitude = change > 0 && change < 0.01 ? "<0.01%" : `${amountFormat.format(change)}%`;
      comparison.append(comparisonArrow(period.change, magnitude, true), document.createTextNode(" vs last year"));
    }
    if (period.matched_subset && period.change != null) {
      comparison.append(element("span", " · matched readings"));
    }
    const peaks = element("span", undefined, "consumption-peaks");
    const historyLabel = {
      day: "Peak hours · same weekday and month",
      month: "Peak days · same calendar month",
      year: "Peak months · average per day",
    };
    peaks.append(element("span", historyLabel[period.period], "consumption-peaks-title"));
    if (period.historical_peaks.length) {
      for (const peak of period.historical_peaks) {
        const row = element("span", undefined, "consumption-peak");
        row.append(element("strong", peak.label), element("span", `${amountFormat.format(peak.average)} ${data.unit}`));
        peaks.append(row);
      }
    } else {
      peaks.append(element("span", "Insufficient historical readings"));
    }
    tile.append(label, total, comparison, peaks);
    tile.onclick = () => select(selectedPeriod === period.period ? undefined : period);
    tiles.append(tile);
    buttons.push(tile);
  }
  output.append(element("p", `Readings through ${cutoff} · ${data.timezone.replaceAll("_", " ")}`, "reading-cutoff"), tiles, chart);
  await select(data.periods.find((period) => period.period === selectedPeriod));
}

async function submitAction(name, body, contentType = "application/json", filename = null) {
  const headers = {"Content-Type": contentType, "X-Utilities-Action": "dashboard"};
  if (filename) headers["X-Utilities-Filename"] = filename.replace(/[^a-zA-Z0-9._ -]/g, "_");
  return api(`/api/write/${name}`, {method: "POST", headers, body});
}

function actionForm(title, fields, action) {
  const outer = element("details", undefined, "card panel");
  outer.append(element("summary", title));
  const form = element("form");
  const save = element("button", "Save");
  form.append(...fields, save);
  outer.append(form);
  form.onsubmit = async (event) => {
    event.preventDefault();
    save.disabled = true;
    note("Saving…");
    try {
      const result = await action(new FormData(form));
      form.reset();
      note(result.message || "Saved.");
      await display();
    } catch (error) {
      note(error.message, true);
    } finally {
      save.disabled = false;
    }
  };
  return outer;
}

function downloads(entries) {
  const list = element("div", undefined, "downloads");
  for (const [key, caption] of Object.entries(entries)) {
    const control = button(caption, async () => {
      try {
        const response = await authorizedRequest(`/api/export/${key}.csv`);
        if (!response.ok) throw new Error("No records are available for this download.");
        const link = element("a");
        link.href = URL.createObjectURL(await response.blob());
        link.download = response.headers.get("content-disposition")?.match(/filename="([^"]+)"/)?.[1] ?? `${key}.csv`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      } catch (error) {
        note(error.message, true);
      }
    });
    list.append(control);
  }
  return list;
}

function billActions(kind) {
  const electricity = kind === "electricity";
  const choices = electricity ? {electricity: "Electricity supplier", sharing: "Energy sharing"}
    : {gas: "Gas, auto-detect", "gas-settlement": "Gas annual settlement", "gas-advance": "Gas monthly advance"};
  const uploader = actionForm("Import a PDF invoice", [
    field("type", "Invoice type", choices, kind),
    field("invoice", "PDF file", "file", "", true),
  ], (data) => {
    const file = data.get("invoice");
    return submitAction(data.get("type"), file, "application/pdf", file.name);
  });
  const exports = electricity ? {"electricity-invoices": "Export supplier bills", "sharing-invoices": "Export sharing bills"}
    : {"gas-invoices": "Export gas bills", "gas-tariffs": "Export gas tariffs"};
  return [uploader, downloads({...exports, [kind]: "Export readings"})];
}

function vehicleActions() {
  const entries = [downloads({vehicle: "Export vehicle ledger"})];
  const today = new Date().toLocaleDateString("sv-SE");
  const recordFields = () => [field("date", "Date", "date", today, true), field("odometer_km", "Odometer (km)", "number", "", true)];
  const form = (title, key, fields) => actionForm(title, fields,
    (data) => submitAction(key, JSON.stringify(Object.fromEntries(data))));
  entries.unshift(form("Log fueling", "fueling", [...recordFields(),
    field("liters", "Litres", "number", "", true), field("total_cost", "Total (€)", "number", "", true),
    field("station_brand", "Station", "text"), field("notes", "Notes", "text")]));
  entries.unshift(form("Log maintenance", "maintenance", [...recordFields(),
    field("subtype", "Service", "text", "", true), field("vendor_name", "Vendor", "text"),
    field("labor_cost", "Labour (€)", "number"), field("parts_cost", "Parts (€)", "number"), field("total_cost", "Total (€)", "number"),
    field("document_ref", "Reference", "text"), field("notes", "Notes", "text")]));
  return entries;
}

const partIcons = {tyre: "🛞", light: "💡", battery: "🔋", filter: "▤", generic: "🔧"};

function showParts(parts, root) {
  if (!parts.length) return;
  const section = element("section", undefined, "vehicle-parts");
  section.append(element("h2", "Vehicle parts"));
  const tiles = element("div", undefined, "part-tiles");
  const dialog = element("dialog", undefined, "card part-dialog");
  const heading = element("h3");
  heading.id = "part-dialog-title";
  dialog.setAttribute("aria-labelledby", heading.id);
  const details = element("dl");
  const controls = element("form");
  controls.method = "dialog";
  const close = element("button", "Close", "secondary");
  close.autofocus = true;
  controls.append(close);
  dialog.append(heading, details, controls);
  let opener;
  dialog.addEventListener("close", () => opener?.focus({preventScroll: true}));
  for (const part of parts) {
    const tile = element("button", undefined, "card part-tile");
    tile.type = "button";
    tile.setAttribute("aria-haspopup", "dialog");
    const icon = element("span", partIcons[part.icon] ?? partIcons.generic, "part-icon");
    icon.setAttribute("aria-hidden", "true");
    const title = element("span", undefined, "part-title");
    title.append(element("strong", part.name), element("span", `${part.brand} · ${part.model}`));
    tile.append(icon, title);
    tile.onclick = () => {
      opener = tile;
      heading.textContent = part.name;
      details.replaceChildren();
      for (const [key, value] of [["Brand", part.brand], ["Model", part.model], ...part.details]) {
        const row = element("div");
        row.append(element("dt", key), element("dd", value));
        details.append(row);
      }
      dialog.showModal();
    };
    tiles.append(tile);
  }
  section.append(tiles, dialog);
  root.append(section);
}

function ctPrecheck() {
  const checklist = element("details", undefined, "ct-checklist");
  checklist.append(element("summary", "Pre-check checklist"));
  const list = element("ul");
  for (const check of [
    "Gather the registration, current insurance, and applicable inspection, tax and conformity documents.",
    "Check tyre pressure, tread depth and visible wear.",
    "Test dipped and main beams, position lights, indicators, brake lights and hazard lights.",
    "Fasten every seat belt and put the warning triangle and reflective vest on the front passenger seat.",
    "Check the horn, windscreen and mirrors. Test the front and rear wipers and washers.",
    "Check for excessive exhaust smoke or unusual exhaust noise.",
  ]) list.append(element("li", check));
  const guide = element("a", "SNCT inspection guide");
  guide.href = "https://snct.lu/preparer-son-controle-technique/";
  guide.rel = "noreferrer";
  guide.target = "_blank";
  checklist.append(list, guide);
  return checklist;
}

function showTasks(tasks, root) {
  const panel = element("section", undefined, "card panel");
  panel.append(element("h2", "Vehicle tasks"));
  if (!tasks.length) panel.append(element("p", "No open tasks.", "muted"));
  const list = element("ul", undefined, "task-list");
  for (const task of tasks) {
    const item = element("li");
    const row = element("label", undefined, `task${task.overdue ? " overdue" : ""}`);
    const check = element("input");
    check.type = "checkbox";
    check.setAttribute("aria-label", `Complete ${task.task_name}`);
    const info = element("div", undefined, "task-info");
    const date = task.due_date ? monthLabel(task.due_date) : "Date pending";
    const details = [task.show_exact_date && task.due_date ? `${date} ${task.due_date.slice(8, 10)}` : date];
    if (task.odometer_km != null) details.push(`${amountFormat.format(task.odometer_km)} km`);
    if (task.overdue) details.push("Overdue");
    info.append(element("strong", task.task_name), element("span", details.join(" · ")));
    check.onchange = async () => {
      check.disabled = true;
      try {
        await submitAction("tasks", JSON.stringify({record_type: task.record_type, record_id: task.record_id, completed: true}));
        note(`Completed ${task.task_name}.`);
        const next = item.nextElementSibling ?? item.previousElementSibling;
        item.remove();
        next?.querySelector("input").focus();
        if (!list.children.length) panel.append(element("p", "No open tasks.", "muted"));
      } catch (error) {
        check.checked = false;
        check.disabled = false;
        note(error.message, true);
      }
    };
    row.append(check, info);
    item.append(row);
    if (task.ct_precheck) item.append(ctPrecheck());
    list.append(item);
  }
  const scroll = element("div", undefined, "task-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", "Open vehicle tasks");
  scroll.append(list);
  panel.append(scroll);
  root.append(panel);
}

function investmentActions(pension) {
  if (pension) {
    const pdf = field("file", "Spuerkeess S-Pension statement PDF", "file", "", true);
    return [actionForm("Import pension statements", [pdf], (values) =>
      submitAction("pension-pdf", values.get("file"), "application/pdf"))];
  }
  const pdf = field("file", "Copernico statement or request in PDF", "file", "", true);
  const csv = field("file", "CSV with isin, date, nav, currency and optional source", "file", "", true);
  csv.querySelector("input").accept = "text/csv,.csv";
  return [
    actionForm("Import a Copernico PDF", [pdf], (values) => submitAction("investment-pdf", values.get("file"), "application/pdf")),
    actionForm("Import NAV history", [csv], (values) => submitAction("investment-nav", values.get("file"), "text/csv")),
  ];
}

function scrollableTable(title, headings, entries) {
  const scroll = element("div", undefined, "investment-scroll");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", title);
  const table = element("table");
  const head = table.createTHead().insertRow();
  for (const heading of headings) {
    const cell = element("th", heading);
    cell.scope = "col";
    head.append(cell);
  }
  const body = table.createTBody();
  for (const entry of entries) {
    const row = body.insertRow();
    for (const value of entry) row.insertCell().append(value);
  }
  scroll.append(table);
  return scroll;
}

function investmentTable(title, headings, entries, output, {collapsed = false, note} = {}) {
  const panel = element("section", undefined, "card panel investment-panel");
  const scroll = scrollableTable(title, headings, entries);
  if (collapsed) {
    const details = element("details");
    details.append(element("summary", title));
    if (note) details.append(element("p", note, "reading-cutoff"));
    details.append(scroll);
    panel.append(details);
  } else {
    panel.append(element("h2", title), scroll);
  }
  output.append(panel);
}

const euros = new Intl.NumberFormat(undefined, {style: "currency", currency: "EUR"});
const percent = new Intl.NumberFormat(undefined, {style: "percent", maximumFractionDigits: 1});
const percentagePoints = new Intl.NumberFormat(undefined, {maximumFractionDigits: 1});
const monthName = new Intl.DateTimeFormat("en-GB", {year: "numeric", month: "short", timeZone: "UTC"});
const navPercent = new Intl.NumberFormat(undefined, {style: "percent", signDisplay: "exceptZero", maximumFractionDigits: 2});
const unitCount = new Intl.NumberFormat(undefined, {maximumFractionDigits: 6});

function showPortfolioSummary(data, output) {
  const tiles = element("div", undefined, "tiles");
  const reported = data.sources.filter((source) => source.day);
  const dateCount = new Set(reported.map((source) => source.day)).size;
  const valuation = dateCount > 1 ? "Sum of statements dated on different days"
    : reported.length ? `Statement dated ${reported[0].day}` : "Import a provider statement";
  const valuationSources = data.sources.filter((source) => !source.cash_flow_only).length;
  const coverage = reported.length > 0 && reported.length < valuationSources
    ? ` · ${reported.length} of ${valuationSources} sources` : "";
  showTiles(tiles, {
    "Total reported value": {value: data.total == null ? "Unavailable" : euros.format(data.total),
      detail: valuation + coverage},
    "Invested": {value: euros.format(data.invested), detail: "Recorded contributions"},
    "Withdrawn": {value: euros.format(data.withdrawn), detail: "Recorded withdrawals"},
  });
  output.append(tiles);
}

function showPortfolioRecords(data, output) {
  const sources = data.sources.map((source) => {
    const label = element(source.cash_flow_only ? "span" : "a", source.name);
    if (!source.cash_flow_only) label.href = `#investments?provider=${source.provider}`;
    return [label, source.day ?? (source.cash_flow_only ? "Bank records only" : "No statement"),
      source.value == null ? "Unavailable" : euros.format(source.value),
      source.weight == null ? "Unavailable" : percent.format(source.weight / 100),
      source.movement_count ? euros.format(source.invested) : "No movements recorded",
      source.movement_count ? euros.format(source.withdrawn) : "No movements recorded"];
  });
  investmentTable("Investment sources", ["Source", "Statement date", "Reported value", "Share",
    "Invested", "Withdrawn"], sources, output);
  if (data.movements.length) {
    const rows = data.movements.map(({day, provider, amount, evidence}) => [
      day, provider, Number(amount) > 0 ? "Contribution" : "Withdrawal", euros.format(Math.abs(Number(amount))), evidence,
    ]);
    investmentTable("Recorded cash movements", ["Date", "Source", "Movement", "Amount", "Record"], rows, output, {collapsed: true});
  }
}

function budgetActions() {
  const pdf = field("file", "Spuerkeess, BGL BNP Paribas or N26 statement PDF", "file", "", true);
  const csv = field("file", "CSV with account, date, description and amount", "file", "", true);
  csv.querySelector("input").accept = ".csv,text/csv";
  return [
    actionForm("Import bank statements", [pdf], (values) => submitAction("budget-pdf", values.get("file"), "application/pdf")),
    actionForm("Import transactions CSV", [csv], (values) => submitAction("budget-csv", values.get("file"), "text/csv")),
  ];
}

const budgetCategoryColors = new Map(Object.entries({
  "Administrative fees": "#b2a689",
  "Bank fees": "#df8d67",
  "Cash withdrawal": "#acb4c3",
  "Dining and canteen": "#f4a458",
  "Education": "#6398e6",
  "Fines": "#da715d",
  "Gifts and support": "#dca3e6",
  "Groceries": "#9ed973",
  "Health": "#f299a1",
  "Health · Dental": "#d581a7",
  "Health · Psychology": "#c87dd7",
  "Home and garden": "#aaa95f",
  "Housing": "#a497fd",
  "Housing assistance": "#bcb2e5",
  "Income tax payment": "#d3988d",
  "Incoming transfers": "#69bfd4",
  "Insurance": "#8f91d4",
  "Interest": "#ade1d0",
  "Legacy investment cash flows": "#95c995",
  "Leisure": "#e8ce64",
  "Other expenses": "#8d9cb3",
  "Other income": "#7eabaa",
  "Pension service fees": "#859dc8",
  "Pets": "#d19e73",
  "Reimbursements": "#51c4a4",
  "Salary": "#77d5b9",
  "Shopping": "#eb80b8",
  "Subscriptions": "#8fc2ef",
  "Tax and government": "#b69e89",
  "Tax refund": "#d8d27e",
  "Telecom": "#7fa7cd",
  "Transport": "#69b3f9",
  "Travel": "#ad86da",
  "Tutoring and babysitting": "#a9d8a6",
  "Uncategorized": "#9a9da6",
  "Unemployment benefits": "#42c890",
  "Utilities": "#54c9d8",
}));

function budgetCategoryColor(name) {
  const knownColor = budgetCategoryColors.get(name);
  if (knownColor) return knownColor;
  let hue = 0;
  for (const character of name) hue = (31 * hue + character.codePointAt(0)) % 360;
  return `hsl(${hue}, 62%, 67%)`;
}

async function showBudgetCategoryTransactions(panel, opener, scope, direction, name) {
  const dialog = element("dialog", undefined, "card part-dialog budget-details");
  const heading = element("h3", name);
  heading.id = "budget-details-title";
  dialog.setAttribute("aria-labelledby", heading.id);
  const content = element("div");
  const summary = element("p", "Loading transactions…", "budget-caption");
  summary.setAttribute("role", "status");
  const controls = element("form");
  controls.method = "dialog";
  const close = element("button", "Close", "secondary");
  close.autofocus = true;
  controls.append(close);
  dialog.append(heading, summary, content, controls);
  panel.append(dialog);
  const request = new AbortController();
  dialog.addEventListener("close", () => {
    request.abort();
    dialog.remove();
    opener.focus({preventScroll: true});
  });
  dialog.showModal();
  try {
    const params = new URLSearchParams({...scope, category: name, direction});
    const data = await api(`/api/view/budget?${params}`, {signal: request.signal});
    const {total, amount, month_count: months, movements} = data;
    summary.textContent = months
      ? `${euros.format(amount)} monthly average · ${euros.format(total)} across ${months} complete ${months === 1 ? "month" : "months"}`
      : `${euros.format(total)} total`;
    if (!movements.length) {
      content.append(element("p", "No transactions in this category for the selected period.", "budget-caption"));
      return;
    }
    const hasShares = movements.some((row) => row.amount !== row.original_amount);
    const headings = ["Date", "Account", direction === "income" ? "From / description" : "To / description", "Memo"];
    headings.push(...(hasShares ? ["Bank amount", "Budget amount"] : ["Amount"]));
    const rows = movements.map((row) => [
      row.day, row.account, row.counterparty || "—", row.memo || "—",
      ...(hasShares ? [euros.format(row.original_amount)] : []), euros.format(row.amount),
    ]);
    content.append(scrollableTable(name, headings, rows));
  } catch (error) {
    if (!request.signal.aborted) summary.textContent = error.message;
  }
}

function budgetBreakdown(direction, total, categories, title, scope, compare = false) {
  const card = element("section", undefined, "card budget-category-card");
  card.append(element("h2", `${title} by category`));
  if (!categories.length) {
    card.append(element("p", `No ${title.toLowerCase()} recorded in this period.`, "muted budget-empty"));
    return card;
  }
  const body = element("div", undefined, "budget-category-body");
  const ring = element("div", undefined, "budget-ring");
  ring.setAttribute("aria-hidden", "true");
  const center = element("div", undefined, "budget-ring-center");
  const sum = element("strong");
  const caption = element("span");
  center.append(sum, caption);
  ring.append(center);
  const list = element("ul", undefined, "budget-category-list");
  const buttons = [];
  const sectors = [];
  let end = 0;
  for (const [index, {amount}] of categories.entries()) {
    if (amount <= 0) continue;
    const start = end;
    end = Math.min(100, end + 100 * amount / total);
    sectors.push({index, start, end});
  }
  if (sectors.length) sectors.at(-1).end = 100;
  let highlighted;
  const showCategory = (active) => {
    if (highlighted === active) return;
    buttons[highlighted]?.removeAttribute("data-highlighted");
    buttons[active]?.setAttribute("data-highlighted", "");
    highlighted = active;
    const segments = sectors.map(({index, start, end}) => {
      const color = active < 0 || active === index ? budgetCategoryColor(categories[index].name) : "#344258";
      return `${color} ${start}% ${end}%`;
    });
    ring.style.backgroundImage = segments.length ? `conic-gradient(${segments.join(", ")})` : "none";
    ring.style.backgroundColor = "#344258";
    sum.textContent = euros.format(categories[active]?.amount ?? total);
    caption.textContent = categories[active]?.name ??
      `${scope.basis === "average" ? "Monthly avg." : "Total"} ${title.toLowerCase()}`;
  };
  const sectorAt = (event) => {
    const box = ring.getBoundingClientRect();
    const radius = box.width / 2;
    const x = event.clientX - box.left - radius;
    const y = event.clientY - box.top - radius;
    const distance = Math.hypot(x, y);
    if (distance < .8 * radius || distance > radius) return -1;
    const angle = (Math.atan2(x, -y) / (2 * Math.PI) + 1) % 1;
    return sectors.find(({end}) => 100 * angle < end)?.index ?? -1;
  };
  ring.onpointermove = (event) => {
    const active = sectorAt(event);
    ring.style.cursor = active < 0 ? "" : "pointer";
    showCategory(active);
  };
  ring.onpointerleave = () => showCategory(-1);
  ring.onclick = (event) => buttons[sectorAt(event)]?.click();
  for (const [index, {name, amount, current, prior}] of categories.entries()) {
    const dot = element("span", undefined, "budget-swatch");
    dot.style.backgroundColor = budgetCategoryColor(name);
    const row = element("button", undefined, "budget-category-row");
    row.type = "button";
    row.setAttribute("aria-haspopup", "dialog");
    row.append(dot, element("span", name, "budget-category-name"),
      element("strong", euros.format(amount)), element("span", total ? percent.format(amount / total) : "—", "budget-category-share"));
    if (compare) row.append(budgetDelta(direction, current, prior, current !== amount, true));
    row.onpointerenter = row.onfocus = () => showCategory(index);
    row.onpointerleave = row.onblur = () => showCategory(-1);
    row.onclick = () => showBudgetCategoryTransactions(card, row, scope, direction, name);
    const item = element("li");
    item.append(row);
    list.append(item);
    buttons.push(row);
  }
  showCategory(-1);
  body.append(ring, list);
  card.append(body);
  return card;
}

function budgetDelta(metric, current, prior, showComparedTotal = false, category = false) {
  const line = element("span", undefined, "budget-comparison");
  if (current == null || prior == null) {
    line.textContent = "No comparable prior-year figure";
    return line;
  }
  const difference = current - prior;
  const lowerIsBetter = metric === "expenses" || metric === "ratio";
  const magnitude = Math.abs(difference);
  const delta = metric === "ratio" ? `${magnitude > 0 && magnitude < 0.05 ? "<0.1" : percentagePoints.format(magnitude)} pp`
    : difference === 0 ? percent.format(0)
    : category && prior === 0 ? "New"
    : prior <= 0 ? euros.format(magnitude)
    : magnitude / prior < 0.0005 ? "<0.1%" : percent.format(magnitude / prior);
  const format = metric === "ratio" ? (value) => percent.format(value / 100) : (value) => euros.format(value);
  const baseline = `${showComparedTotal ? format(current) + " " : ""}vs ${format(prior)}`;
  line.append(comparisonArrow(difference, delta, lowerIsBetter), element("span", baseline));
  return line;
}

const budgetLabels = {income: "Income", expenses: "Expenses"};

function budgetMetrics(data) {
  const tiles = element("div", undefined, "tiles budget-metrics");
  const {comparison: compare} = data;
  const delta = (metric) => compare && budgetDelta(metric, compare.current[metric], compare.prior[metric],
    compare.current[metric] !== data[metric]);
  const ratioDetail = data.ratio == null ? "No recorded income"
    : compare && compare.current.ratio == null ? "No income on matching dates"
    : compare && compare.prior.ratio == null ? "No prior-year income on matching dates"
    : compare ? "" : "No matching prior-year statement dates";
  showTiles(tiles, {
    "Income": {value: euros.format(data.income), comparison: delta("income")},
    "Expenses": {value: euros.format(data.expenses), comparison: delta("expenses")},
    "Net cash flow": {value: euros.format(data.net), comparison: delta("net")},
    "Expenses / income": {value: data.ratio == null ? "—" : percent.format(data.ratio / 100),
      detail: ratioDetail, comparison: compare?.current.ratio != null && compare.prior.ratio != null && delta("ratio")},
  });
  return tiles;
}

function showBudgetAverages(data, output) {
  const averages = data.averages;
  const section = element("section", undefined, "budget-averages");
  section.append(element("h2", "Monthly averages year to date"));
  if (!averages?.current) {
    section.append(element("p", "No fully covered months in this year through the selected month.", "budget-caption"));
  } else {
    const count = `${averages.month_count} complete ${averages.month_count === 1 ? "month" : "months"}`;
    const scope = `${count} through ${monthLabel(averages.through)}`;
    section.append(element("p", averages.prior ? `${scope} · same months in ${averages.prior_year}` : scope, "budget-caption"));
    const tiles = element("div", undefined, "tiles budget-metrics");
    showTiles(tiles, {
      "Average monthly income": {value: euros.format(averages.current.income),
        comparison: budgetDelta("income", averages.current.income, averages.prior?.income)},
      "Average monthly expenses": {value: euros.format(averages.current.expenses),
        comparison: budgetDelta("expenses", averages.current.expenses, averages.prior?.expenses)},
    });
    section.append(tiles);
  }
  output.append(section);
}

function showAnnualBudget(data, output) {
  const {account, annual, year} = data;
  const previous = Number(year) - 1;
  const caption = annual.comparison
    ? `${year} vs ${previous} · Arrows compare dates covered in both years for each account`
    : `${year} · No comparable statements for ${previous}`;
  const filters = element("div", undefined, "budget-filters");
  const basis = field("category-basis", "Show categories as",
    {total: "Year total", average: "Monthly average"}, budgetCategoryBasis);
  filters.append(basis);
  const explanation = element("p", undefined, "budget-caption");
  const breakdowns = element("div", undefined, "budget-breakdowns");
  const render = () => {
    const average = budgetCategoryBasis === "average";
    const view = average ? annual.monthly_average : annual;
    explanation.hidden = !average;
    breakdowns.replaceChildren();
    if (!view) {
      explanation.textContent = "No complete statement months for this year.";
      return;
    }
    if (average) {
      const {month_count: months, compared_months: compared} = view;
      explanation.textContent = `${months} complete ${months === 1 ? "month" : "months"} in ${year} · ` +
        (compared ? `Arrows compare ${compared} matching ${compared === 1 ? "month" : "months"} in both years`
          : "No comparable complete months last year");
    }
    const scope = {account, year, basis: budgetCategoryBasis};
    for (const direction of ["expenses", "income"]) {
      breakdowns.append(budgetBreakdown(direction, view[direction], view.breakdown[direction],
        budgetLabels[direction], scope, average ? view.compared_months > 0 : Boolean(view.comparison)));
    }
  };
  basis.querySelector("select").onchange = (event) => {
    budgetCategoryBasis = event.target.value;
    render();
  };
  output.append(element("p", caption, "budget-caption"), budgetMetrics(annual), filters, explanation, breakdowns);
  render();
}

function showBudgetSummary(data, output) {
  if (!data.lifetime) {
    output.append(element("p", "Import a Spuerkeess, BGL or N26 EUR bank statement, or a transactions CSV, to start your budget.", "card panel"));
    return;
  }
  const filters = element("div", undefined, "budget-filters");
  const account = field("account", "Account", Object.fromEntries([
    ["", "All accounts · Personal budget"], ...data.accounts.map(({id, name}) => [id, name]),
  ]), data.account);
  const month = field("month", "Period", Object.fromEntries([
    ...[...data.years].reverse().map((year) => [`year:${year}`, `${year} · Annual`]),
    ...data.months.map((stamp) => [stamp, monthLabel(stamp)]),
  ]), data.year ? `year:${data.year}` : data.month);
  account.querySelector("select").onchange = (event) => {
    const id = event.target.value;
    const months = id ? data.accounts.find((item) => item.id === id).months
      : data.combined_months;
    const params = {account: id};
    if (data.year) {
      if (months.some((stamp) => stamp.startsWith(data.year))) params.year = data.year;
    } else if (months.length) {
      params.month = months.includes(data.month) ? data.month : months[0];
    }
    openView("budget", params);
  };
  month.querySelector("select").onchange = (event) => {
    const period = event.target.value;
    const params = period.startsWith("year:") ? {year: period.slice(5)} : {month: period};
    params.account = data.account;
    openView("budget", params);
  };
  filters.append(account, month);
  let scope = "Income includes incoming account transfers. Net cash flow deducts expenses and outgoing account transfers.";
  if (!data.account) {
    const through = new Intl.DateTimeFormat("en-GB", {dateStyle: "medium", timeZone: "UTC"})
      .format(new Date(data.combined_through));
    const shares = data.accounts.filter(({share}) => share !== 100)
      .map(({name, share}) => `${share}% default share for ${name}`);
    scope = [`Statements through ${through}`, ...shares, "Account transfers excluded"].join(" · ");
  }
  output.append(filters, element("p", scope, "budget-caption"));
  if (data.year) {
    showAnnualBudget(data, output);
    return;
  }
  const compare = data.comparison;
  const label = monthLabel(data.month);
  const period = compare ? `${label} vs ${monthLabel(compare.month)}` : label;
  const captions = [period];
  if (!data.account) {
    const missing = data.accounts.filter((item) => !item.months.includes(data.month));
    if (missing.length) captions.push(`No statement for ${missing.map(({name}) => name).join(", ")}`);
  }
  if (data.covered_days < data.month_days) {
    captions.push(data.account ? `${data.covered_days} of ${data.month_days} days covered`
      : `${data.covered_days} of ${data.month_days} days covered by every account`);
  }
  if (compare?.days != null) captions.push(`Arrows compare ${compare.days} matching days`);
  if (!compare) captions.push("No comparable prior-year statement dates");
  const compositions = element("div", undefined, "budget-breakdowns");
  for (const direction of ["expenses", "income"]) {
    compositions.append(budgetBreakdown(direction, data[direction], data.breakdown[direction],
      budgetLabels[direction], {account: data.account, month: data.month}, direction === "expenses" && Boolean(compare)));
  }
  output.append(element("p", captions.join(" · "), "budget-caption"), budgetMetrics(data));
  if (compare || data.averages?.prior) {
    output.append(element("p",
      "Green indicates higher income or net cash flow, lower expenses, or a lower share spent. Red indicates the reverse.",
      "budget-caption"));
  }
  output.append(element("p", "Budget totals exclude current investment movements, rental deposits, personal loan cash flows and purchases made on behalf of others.",
      "budget-caption"), compositions);
  showBudgetAverages(data, output);
}

async function showBudgetCharts(data, output, cancelled) {
  const [monthly, daily, cumulative] = data.figures;
  const grid = element("div", undefined, "charts-grid budget-charts");
  output.append(grid);
  if (data.year) {
    if (!data.annual.changes.length) {
      output.append(element("p", "Import statements with matching dates in consecutive years to see category changes.", "budget-caption"));
      await renderDashboardCharts(grid, [monthly], cancelled);
      return;
    }
    const series = ["expenses", "income"].flatMap((direction) => data.annual.changes
      .filter((category) => category.direction === direction)
      .map(({name, points}) => ({name: `${budgetLabels[direction]} · ${name}`, color: budgetCategoryColor(name), points, type: "bar"})));
    await renderDashboardCharts(grid, [monthly, {
      title: "Year-over-year change by category",
      glossary: "Change in euros versus the preceding calendar year. Each account contributes only for dates with statements in both years. Gaps indicate years without comparable dates.",
      seriesPicker: "Budget category", budget: true, axes: ["Change · EUR"], categories: data.years, series,
    }], cancelled);
    return;
  }

  const {start, end, income, expenses, net} = data.lifetime;
  const section = element("section", undefined, "budget-lifetime");
  section.append(element("h2", "All-time cash flow"),
    element("p", `Imported records from ${start} to ${end}`, "budget-caption"));
  const tiles = element("div", undefined, "tiles budget-metrics");
  showTiles(tiles, {
    "Total income": {value: euros.format(income)},
    "Total expenses": {value: euros.format(expenses)},
    "Net cash flow": {value: euros.format(net)},
  });
  const chart = element("div");
  section.append(tiles, chart);
  output.append(section);
  await Promise.all([
    renderDashboardCharts(grid, [monthly, daily], cancelled),
    renderDashboardCharts(chart, [cumulative], cancelled),
  ]);
}

function showPensionSummary(data, output) {
  const latest = data.statements[0];
  if (!latest) {
    output.append(element("p", "Import your Spuerkeess S-Pension statements to see contract value and LUX-PENSION fund performance.", "card panel"));
    return;
  }
  const tiles = element("div", undefined, "tiles");
  showTiles(tiles, {
    "Latest contract value": {value: euros.format(latest.value), detail: `Statement dated ${latest.day}`},
    "Documented contributions": {value: euros.format(data.documented_contributions), detail: `From ${data.statements.length} imported statements`},
    "Fund NAV change": {
      value: data.fund_change == null ? "—" : navPercent.format(data.fund_change / 100),
      detail: data.fund_change == null ? "Requires a second statement" : `Since ${data.first_day} · LUX-PENSION`,
    },
  });
  output.append(tiles);
}

function showPensionRecords(data, output) {
  if (!data.statements.length) return;
  const entries = data.statements.map(({day, value, contribution, nav}) => [
    day, euros.format(value), euros.format(contribution), euros.format(nav),
  ]);
  investmentTable("Statement history", ["Date", "Contract value", "Contribution", "Unit price"], entries, output, {collapsed: true});
}

function showInvestmentSummary(data, output) {
  if (!data.statement_day) {
    output.append(element("p", "Import a Copernico position statement to see your holdings and add NAV history to chart fund performance.", "card panel"));
    return;
  }
  const tiles = element("div", undefined, "tiles");
  showTiles(tiles, {
    "Latest reported value": {value: euros.format(data.total), detail: `Statement dated ${data.statement_day}`},
    "Fund positions": {value: String(data.positions.length), detail: "From the latest Copernico statement"},
    "Funds with NAV history": {value: String(data.priced_funds), detail: "Performance in each fund's quote currency"},
  });
  output.append(tiles);
  if (data.priced_funds) output.append(element("p", "Each series starts at 0% on its first available quote from subscription. Fund NAV changes exclude personal cash flows, fees and currency conversion.", "reading-cutoff"));
  else output.append(element("p", "Import dated NAV observations for your share classes to see historical fund performance.", "reading-cutoff"));
}

function showInvestmentRecords(data, output) {
  if (data.statement_history.length) {
    const entries = data.statement_history.map(({day, value, contribution, withdrawal}) => [
      day, ...[value, contribution, withdrawal].map((amount) => amount == null ? "—" : euros.format(Number(amount))),
      [value != null ? "Copernico statement" : "", contribution != null || withdrawal != null ? "Bank statement" : ""]
        .filter(Boolean).join(" + "),
    ]);
    investmentTable("Statement history", ["Date", "Portfolio value", "Contribution", "Withdrawal", "Source"], entries, output, {
      collapsed: true,
      note: "Portfolio values come from Copernico statements. Contributions and withdrawals use bank booking dates. Each fund has its own unit price.",
    });
  }
  if (data.positions.length) {
    const entries = data.positions.map((position) => {
      const instrument = element("div", undefined, "investment-fund");
      instrument.append(element("strong", position.name), element("small", position.isin));
      const nav = position.nav;
      const result = element("div", "History unavailable", "investment-nav");
      if (nav) {
        const change = navPercent.format(nav.change / 100);
        result.replaceChildren(element("strong", `${change} · ${nav.currency}`, nav.change >= 0 ? "gain" : "loss"),
          element("small", `${nav.from} to ${nav.through}`));
        const sources = element("small", undefined, "investment-sources");
        for (const source of nav.sources) {
          let url;
          try { url = new URL(source); } catch { continue; }
          if (url.protocol !== "https:") continue;
          const link = element("a", "NAV source");
          link.href = url.href;
          link.target = "_blank";
          link.rel = "noreferrer";
          link.title = url.hostname;
          sources.append(link);
        }
        if (sources.childElementCount) result.append(sources);
      }
      const weight = position.weight == null ? "" : ` (${amountFormat.format(position.weight)}%)`;
      return [instrument, monthLabel(position.subscribed), euros.format(position.value) + weight, result];
    });
    investmentTable("Current holdings", ["Fund / share class", "Subscribed", "Statement value / weight", "NAV change and coverage"], entries, output);
  }
  if (data.requests.length) {
    const entries = data.requests.map((row) => {
      const fund = element("div", undefined, "investment-fund");
      fund.append(element("strong", row.name), element("small", row.isin));
      return [monthLabel(row.day), fund, row.kind, Number(row.amount) ? euros.format(row.amount) : "Unspecified",
        row.units == null ? "Unspecified" : unitCount.format(row.units)];
    });
    investmentTable("Order requests", ["Requested", "Fund / share class", "Type", "Amount", "Units"], entries, output);
  }
}

const incomeMoney = (cents) => cents == null ? "—" : euros.format(cents / 100);
const incomeChange = (cents) => cents > 0 ? "+" + incomeMoney(cents) : incomeMoney(cents);

function incomeSeries(name, points, type = "line") {
  return {name, type, points: points.map((amount) => amount == null ? null : amount / 100)};
}

async function showIncomeDetails(data, output, cancelled) {
  const {comparison, history} = data;
  const panel = element("section", undefined, "card panel income-breakdown");
  const heading = element("div", undefined, "income-month-heading");
  const options = Object.fromEntries(history.filter((row) => row.amounts).toReversed()
    .map(({period}) => [period, monthLabel(period)]));
  const picker = field("period", "Payslip month", options, comparison.period);
  picker.querySelector("select").onchange = (event) => {
    openView("income", {period: event.target.value});
  };
  heading.append(element("h2", "Payslip breakdown"), picker);
  const {totals: amounts, previous, lines} = comparison;
  const selected = history.find(({period}) => period === comparison.period);
  const tiles = element("div", undefined, "tiles");
  showTiles(tiles, {
    "Gross pay": {value: incomeMoney(amounts.gross)},
    "Net before adjustments": {value: incomeMoney(amounts.net)},
    "Net paid": {value: incomeMoney(amounts.paid),
      detail: previous ? `${incomeChange(selected.change)} vs ${options[previous]}` : undefined},
  });
  const bases = [`Subject to contributions ${incomeMoney(amounts.contribution_total)}`,
    `taxable pay ${incomeMoney(amounts.taxable)}`];
  if (amounts.taxable_np != null) bases.push(`non-periodic taxable pay ${incomeMoney(amounts.taxable_np)}`);
  if (amounts.tax_exemptions) bases.push(`tax exemptions ${incomeMoney(amounts.tax_exemptions)}`);
  if (comparison.salary_index) bases.push(`salary index ${comparison.salary_index}`);
  const chart = element("div");
  panel.append(heading, tiles, element("p", bases.join(" · "), "reading-cutoff income-basis"), chart);
  const basis = lines.filter((line) => line.present && (line.quantity != null || line.rate != null));
  if (basis.length) {
    const details = element("details", undefined, "chart-milestones");
    const list = element("ul");
    for (const line of basis) {
      const inputs = [];
      if (line.quantity != null) inputs.push(`${unitCount.format(Number(line.quantity))} × ${incomeMoney(line.unit_value)}`);
      if (line.rate != null) inputs.push(`${line.rate}% on ${incomeMoney(line.base)}`);
      list.append(element("li", `${line.label} · ${inputs.join(" · ")}`));
    }
    details.append(element("summary", "How amounts were calculated"), list);
    panel.append(details);
  }
  output.append(panel);
  const ordered = [...lines].sort((a, b) => a.group.localeCompare(b.group) || Math.abs(b.amount) - Math.abs(a.amount));
  const series = [incomeSeries(options[comparison.period], ordered.map(({amount}) => amount), "bar")];
  if (previous) series.push(incomeSeries(options[previous], ordered.map(({amount, change}) => amount - change), "bar"));
  await renderDashboardCharts(chart, [{
    title: "Earnings, deductions and adjustments", axes: ["EUR"], horizontal: true, eur: true,
    categories: ordered.map(({label}) => label), series,
    glossary: "Each bar shows how a payslip line affects payment. Negative amounts reduce pay.",
  }], cancelled);
}

async function showIncome(data, output, cancelled) {
  if (!data.history) return;
  const {history, annual} = data;
  const latest = history.at(-1);
  const tiles = element("div", undefined, "tiles");
  const period = monthLabel(latest.period);
  showTiles(tiles, {
    "Latest net paid": {value: incomeMoney(latest.amounts.paid),
      detail: latest.change == null ? period : `${period} · ${incomeChange(latest.change)} vs prior month`},
    "Latest base salary": {value: incomeMoney(latest.amounts.base), detail: period},
    "Payslip coverage": {value: `${data.month_count} months`,
      detail: `${monthLabel(data.start)} to ${monthLabel(data.end)}`},
  });
  const grid = element("div", undefined, "charts-grid");
  const monthly = {axes: ["EUR"], eur: true, categories: history.map(({period}) => period),
    milestones: data.milestones, activeMilestone: true};
  const years = annual.filter(({months}) => months).toReversed();
  const totals = [
    ["Gross pay", "gross"], ["Net paid", "paid"], ["Base salary", "base"], ["Other gross earnings", "other_earnings"],
    ["Social contributions", "social"], ["Withholding", "withholding"], ["Tax credits", "credits"],
    ["Recalculations", "recalculations"], ["Net before adjustments", "net"], ["After-net adjustments", "after_net"],
  ];
  output.append(tiles, grid);
  const payroll = renderDashboardCharts(grid, [
    {...monthly, title: "Pay over time",
      series: totals.slice(0, 3).map(([label, key]) => incomeSeries(label, history.map(({amounts}) => amounts?.[key])))},
    {...monthly, title: "Payroll components over time",
      glossary: "Negative amounts reduce the payment. Missing payslips leave a gap in the chart.",
      seriesPicker: "Payroll component", series: data.components.map(({label, points}) => incomeSeries(label, points))},
    {...monthly, title: "Change in net pay", glossary: "Change from the previous calendar month, where both payslips are available.",
      series: [incomeSeries("Net pay change", history.map(({change}) => change), "bar")]},
    {title: "Annual payroll", axes: ["EUR"], eur: true, seriesPicker: "Annual measure",
      glossary: "Each total covers only the months shown. Year-over-year changes use the same calendar months in both years.",
      categories: years.map(({year, months}) => `${year} · ${months}/12`),
      series: [...totals.map(([label, key]) => incomeSeries(label, years.map(({amounts}) => amounts[key]), "bar")),
        incomeSeries("Net paid change vs prior year", years.map(({paid_change}) => paid_change), "bar")]},
  ], cancelled);
  const payslip = showIncomeDetails(data, output, cancelled);
  const checked = annual.filter(({certificate}) => Object.keys(certificate).length);
  if (checked.length) {
    const panel = element("section", undefined, "card panel");
    const checks = element("div", undefined, "tiles");
    const labels = {gross: "Gross pay", taxable: "Taxable pay", withholding: "Tax withheld"};
    showTiles(checks, Object.fromEntries(checked.map(({year, months, certificate, difference}) => {
      const fields = Object.keys(certificate);
      const complete = months === 12;
      const mismatches = fields.filter((key) => difference[key] !== 0);
      const value = !complete ? `${months}/12 payslips` : mismatches.length ? "Difference found" : "Totals match";
      const detail = complete ? fields.map((key) => `${labels[key]} ${incomeChange(difference[key])}`).join(" · ")
        : "A full year is needed to compare totals";
      return [String(year), {value, detail}];
    })));
    panel.append(element("h2", "Annual certificate checks"), checks);
    output.append(panel);
  }
  await Promise.all([payroll, payslip]);
}

async function display() {
  const requestId = ++sequence;
  const [section, query] = location.hash.slice(1).split("?");
  const params = new URLSearchParams(query);
  const next = ["vehicle", "investments", "income", "budget"].includes(section) ? section : "utilities";
  const vehicle = next === "vehicle";
  const utility = next === "utilities";
  const investing = next === "investments";
  const budgeting = next === "budget";
  const provider = ["pension", "copernico"].includes(params.get("provider")) ? params.get("provider") : "overview";
  const pension = provider === "pension";
  const portfolio = provider === "overview";
  if (utility) params.set("kind", params.get("kind") === "gas" ? "gas" : "electricity");
  else params.delete("view");
  if (investing) params.set("provider", provider);
  if (next !== current || params.get("kind") !== activeParams?.get("kind")) selectedPeriod = undefined;
  current = next;
  activeParams = params;
  viewRequest?.abort();
  viewRequest = new AbortController();
  for (const link of byId("dashboard-bar").querySelectorAll("nav a")) {
    const active = link.hash === `#${next}`;
    link.classList.toggle("active", active);
    if (active) {
      link.setAttribute("aria-current", "page");
      byId("page-title").replaceChildren(link.querySelector(".icon").cloneNode(true), link.querySelector(".nav-text").textContent);
      byId("breadcrumb-section").textContent = link.querySelector(".nav-text").textContent;
    } else link.removeAttribute("aria-current");
  }
  byId("sync").hidden = !utility;
  byId("refresh-progress").hidden = !utility || !byId("sync").disabled;
  utilityTabs.hidden = !utility;
  for (const tab of utilityTabs.querySelectorAll("button")) {
    tab.setAttribute("aria-pressed", String(tab.dataset.kind === params.get("kind")));
  }
  investmentTabs.hidden = !investing;
  for (const tab of investmentTabs.querySelectorAll("button")) {
    tab.setAttribute("aria-pressed", String(tab.dataset.provider === params.get("provider")));
  }
  const nextControls = investing ? params.get("provider") : next;
  if (nextControls !== controlKey) {
    controlKey = nextControls;
    const controls = vehicle ? vehicleActions() : investing && !portfolio ? investmentActions(pension) : [];
    byId("actions").replaceChildren(...controls);
  }
  const output = byId("output");
  clearDashboardCharts(output);
  output.setAttribute("aria-busy", "true");
  byId("chart-status").textContent = "Loading records…";
  const cancelled = () => requestId !== sequence;
  try {
    const data = await api(`/api/view/${current}?${params}`, {signal: viewRequest.signal});
    if (cancelled()) return;
    let history = output;
    if (utility) {
      showContracts(data.contracts, output);
      if (data.consumption.periods.length) await showConsumption(data.consumption, output, cancelled);
      else output.append(element("p", data.consumption.message, "card panel"));
      if (cancelled()) return;
      history = element("section", undefined, "bill-history");
      const header = element("div", undefined, "bill-header");
      const tools = element("div", undefined, "bill-actions");
      tools.append(...billActions(params.get("kind")));
      header.append(element("h2", "Bills"), tools);
      history.append(header);
      output.append(history);
    }
    if (investing) (portfolio ? showPortfolioSummary : pension ? showPensionSummary : showInvestmentSummary)(data, output);
    if (budgeting) showBudgetSummary(data, output);
    if (next === "income") await showIncome(data, output, cancelled);
    if (cancelled()) return;
    if (data.message) history.append(element("p", data.message, "card panel"));
    if (data.metrics) {
      const tiles = element("div", undefined, "tiles");
      showTiles(tiles, data.metrics);
      output.append(tiles);
    }
    if (data.parts) showParts(data.parts, output);
    if (data.tasks) showTasks(data.tasks, output);
    const figures = (data.figures ?? []).filter((figure) => figure.series.length);
    if (budgeting && data.lifetime) {
      await showBudgetCharts(data, output, cancelled);
    } else if (figures.length) {
      const grid = element("div", undefined, investing ? "charts-grid investment-charts" : "charts-grid");
      history.append(grid);
      await renderDashboardCharts(grid, figures, cancelled);
    }
    if (cancelled()) return;
    if (budgeting) {
      const imports = element("div", undefined, "budget-imports");
      imports.append(...budgetActions());
      output.append(imports);
    }
    if (investing) (portfolio ? showPortfolioRecords : pension ? showPensionRecords : showInvestmentRecords)(data, output);
    byId("chart-status").textContent = "Records loaded.";
  } catch (error) {
    if (!cancelled()) note(error.message, true);
  } finally {
    if (!cancelled()) output.setAttribute("aria-busy", "false");
  }
}

function openView(section, params) {
  note("");
  const target = `#${section}?${new URLSearchParams(params)}`;
  if (location.hash === target) display();
  else location.hash = target;
}

function setNavigation(state) {
  document.body.dataset.nav = state;
  const open = state === "open";
  navigation.setAttribute("aria-expanded", String(narrowLayout.matches ? open : state !== "compact"));
  byId("sidebar-backdrop").hidden = !open;
}

navigation.onclick = () => {
  const state = narrowLayout.matches ? "open" : "compact";
  const next = document.body.dataset.nav === state ? "" : state;
  setNavigation(next);
  if (next === "open") byId("dashboard-bar").querySelector("nav a.active")?.focus();
};
narrowLayout.addEventListener("change", () => setNavigation(""));
byId("sidebar-backdrop").onclick = () => { setNavigation(""); navigation.focus(); };
byId("dashboard-bar").addEventListener("click", (event) => {
  if (narrowLayout.matches && event.target.closest("a")) {
    setNavigation("");
    navigation.focus();
  }
});
window.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.body.dataset.nav === "open") {
    setNavigation("");
    navigation.focus();
  }
});

byId("sync").onclick = async () => {
  const sync = byId("sync");
  const bar = byId("refresh-bar");
  const label = byId("refresh-label");
  const panel = byId("refresh-progress");
  sync.disabled = true;
  panel.hidden = false;
  bar.value = 0;
  label.textContent = "Preparing to refresh";
  note("");
  let active = true;
  let timer;
  async function updateProgress() {
    try {
      const progress = await api("/api/refresh");
      if (active && progress.running) {
        bar.max = progress.total;
        bar.value = progress.completed;
        label.textContent = progress.label;
      }
    } finally {
      if (active) timer = setTimeout(() => updateProgress().catch(() => {}), 350);
    }
  }
  timer = setTimeout(() => updateProgress().catch(() => {}), 150);
  try {
    await submitAction("refresh", "{}");
    bar.value = bar.max;
    label.textContent = "Readings refreshed";
    if (current === "utilities") await display();
  } catch (error) {
    label.textContent = "Refresh failed";
    note(error.message, true);
  } finally {
    active = false;
    clearTimeout(timer);
    sync.disabled = false;
  }
};

async function start() {
  const pending = location.hash.match(/^#authorize=([A-Za-z0-9_-]{43})$/)?.[1];
  if (location.hash.startsWith("#authorize=")) history.replaceState(null, "", "/");
  try {
    ownerKey = pending || localStorage.getItem(ownerStorage);
    const status = ownerKey && await authorizedRequest("/api/view/status");
    if (!status?.ok) {
      byId("authorization-status").textContent = "This browser is locked. Open the dashboard from its installer to authorize this browser.";
      return;
    }
    if (pending) localStorage.setItem(ownerStorage, pending);
    byId("authorize").hidden = true;
    byId("dashboard-bar").hidden = false;
    byId("topbar").hidden = false;
    byId("dashboard-content").hidden = false;
    setNavigation("");
    window.addEventListener("hashchange", display);
    await display();
  } catch {
    byId("authorization-status").textContent = "The dashboard could not authorize this browser. Allow local website storage and open it from the installer again.";
  }
}

start();
