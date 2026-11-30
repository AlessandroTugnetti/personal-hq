"use strict";

const byId = (id) => document.getElementById(id);
let current;
let activeParams;
let viewRequest;
let sequence = 0;
let selectedPeriod;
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
      const direction = period.change > 0 ? "up" : period.change < 0 ? "down" : "flat";
      const arrow = {up: "↑", down: "↓", flat: "→"}[direction];
      const change = Math.abs(period.change);
      const magnitude = change > 0 && change < 0.01 ? "<0.01%" : `${amountFormat.format(change)}%`;
      const delta = element("span", `${arrow} ${magnitude}`, `delta ${direction}`);
      delta.setAttribute("aria-label", `${direction === "flat" ? "No change" : direction + " " + magnitude}`);
      comparison.append(delta, document.createTextNode(" vs last year"));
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

function investmentTable(title, headings, entries, output, {collapsed = false} = {}) {
  const panel = element("section", undefined, "card panel investment-panel");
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
  if (collapsed) {
    const details = element("details");
    details.append(element("summary", title), scroll);
    panel.append(details);
  } else {
    panel.append(element("h2", title), scroll);
  }
  output.append(panel);
}

const euros = new Intl.NumberFormat(undefined, {style: "currency", currency: "EUR"});
const percent = new Intl.NumberFormat(undefined, {style: "percent", maximumFractionDigits: 1});
const monthName = new Intl.DateTimeFormat("en-GB", {year: "numeric", month: "short", timeZone: "UTC"});
const navPercent = new Intl.NumberFormat(undefined, {style: "percent", signDisplay: "exceptZero", maximumFractionDigits: 2});
const unitCount = new Intl.NumberFormat(undefined, {maximumFractionDigits: 6});

function showPortfolioSummary(data, output) {
  const tiles = element("div", undefined, "tiles");
  showTiles(tiles, {
    "Total reported value": {value: data.total == null ? "Unavailable" : euros.format(data.total),
      detail: "Latest statement for each source"},
    "Invested": {value: euros.format(data.invested), detail: "Recorded contributions"},
    "Withdrawn": {value: euros.format(data.withdrawn), detail: "Recorded withdrawals"},
  });
  output.append(tiles);
}

function showPortfolioRecords(data, output) {
  const sources = data.sources.map((source) => {
    const link = element("a", source.name);
    link.href = `#investments?provider=${source.provider}`;
    return [link, source.day ?? "No statement", source.value == null ? "Unavailable" : euros.format(source.value),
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
  const pdf = field("file", "Spuerkeess bank statement PDF", "file", "", true);
  const csv = field("file", "CSV with account, date, description and amount", "file", "", true);
  csv.querySelector("input").accept = ".csv,text/csv";
  return [
    actionForm("Import bank statements", [pdf], (values) => submitAction("budget-pdf", values.get("file"), "application/pdf")),
    actionForm("Import transactions CSV", [csv], (values) => submitAction("budget-csv", values.get("file"), "text/csv")),
  ];
}

const budgetPalettes = {
  expenses: ["#a497fd", "#f6b477", "#69b3f9", "#ef8b9f", "#e3d27a", "#92d6b3", "#98a7bd"],
  income: ["#48d8b4", "#71b5ff", "#c0a5f3", "#ecd27c", "#e69da6", "#9dd2d9", "#98a7bd"],
};

function budgetBreakdown(direction, total, categories) {
  const title = direction === "expenses" ? "Expenses" : "Income";
  const card = element("section", undefined, "card budget-category-card");
  card.append(element("h2", `${title} by category`));
  if (!categories.length) {
    card.append(element("p", `No ${title.toLowerCase()} recorded for this month.`, "muted budget-empty"));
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
  const palette = budgetPalettes[direction];
  const buttons = [];
  let selected = -1;
  const showCategory = (active) => {
    let start = 0;
    const segments = categories.map(({amount}, index) => {
      const finish = index === categories.length - 1 ? 100 : start + 100 * amount / total;
      const color = active < 0 || active === index ? palette[index % palette.length] : "#344258";
      const segment = `${color} ${start}% ${finish}%`;
      start = finish;
      return segment;
    });
    ring.style.backgroundImage = categories.length === 1 ? "none" : `conic-gradient(${segments.join(", ")})`;
    ring.style.backgroundColor = palette[0];
    sum.textContent = euros.format(categories[active]?.amount ?? total);
    caption.textContent = categories[active]?.name ?? `Total ${title.toLowerCase()}`;
  };
  for (const [index, {name, amount}] of categories.entries()) {
    const dot = element("span", undefined, "budget-swatch");
    dot.style.backgroundColor = palette[index % palette.length];
    const row = element("button", undefined, "budget-category-row");
    row.type = "button";
    row.setAttribute("aria-pressed", "false");
    row.append(dot, element("span", name, "budget-category-name"),
      element("strong", euros.format(amount)), element("span", percent.format(amount / total), "budget-category-share"));
    row.onclick = () => {
      selected = selected === index ? -1 : index;
      buttons.forEach((item, i) => item.setAttribute("aria-pressed", String(i === selected)));
      showCategory(selected);
    };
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

function budgetDelta(metric, current, prior) {
  const line = element("span", undefined, "budget-comparison");
  if (current == null || prior == null) {
    line.textContent = "No comparable prior-year figure";
    return line;
  }
  const difference = current - prior;
  const arrow = difference > 0 ? "↑" : difference < 0 ? "↓" : "→";
  const lowerIsBetter = metric === "expenses" || metric === "ratio";
  const tone = difference === 0 ? "flat" : (difference < 0) === lowerIsBetter ? "better" : "worse";
  const magnitude = Math.abs(difference);
  const delta = metric === "ratio" ? `${amountFormat.format(magnitude)} pp`
    : prior <= 0 && difference !== 0 ? euros.format(magnitude)
    : percent.format(prior === 0 ? 0 : magnitude / prior);
  const baseline = metric === "ratio" ? percent.format(prior / 100) : euros.format(prior);
  line.append(element("strong", `${arrow} ${delta}`, `budget-delta ${tone}`),
    element("span", `vs ${baseline}`));
  return line;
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

function showBudgetSummary(data, output) {
  if (!data.accounts.length) {
    output.append(element("p", "Import a Spuerkeess EUR bank statement or a transactions CSV to start your budget.", "card panel"));
    return;
  }
  const filters = element("div", undefined, "budget-filters");
  const account = field("account", "Account", Object.fromEntries([
    ["", "All accounts"], ...data.accounts.map(({id, name}) => [id, name]),
  ]), data.account);
  const month = field("month", "Month", Object.fromEntries(
    data.months.map((stamp) => [stamp, monthLabel(stamp)])), data.month);
  account.querySelector("select").onchange = (event) => openView("budget", {account: event.target.value, history: data.history});
  month.querySelector("select").onchange = (event) => openView("budget", {account: data.account, month: event.target.value, history: data.history});
  filters.append(account, month);
  const tiles = element("div", undefined, "tiles budget-metrics");
  const compare = data.comparison;
  const comparison = (metric) => budgetDelta(metric, compare?.current[metric], compare?.prior[metric]);
  showTiles(tiles, {
    "Income": {value: euros.format(data.income), comparison: comparison("income")},
    "Expenses": {value: euros.format(data.expenses), comparison: comparison("expenses")},
    "Net cash flow": {value: euros.format(data.net), comparison: comparison("net")},
    "Expenses / income": {value: data.ratio == null ? "Unavailable" : percent.format(data.ratio / 100),
      comparison: comparison("ratio")},
  });
  const priorMonth = compare?.month ?? `${String(Number(data.month.slice(0, 4)) - 1).padStart(4, "0")}${data.month.slice(4)}`;
  const period = `${monthLabel(data.month)} vs ${monthLabel(priorMonth)}`;
  const caption = compare?.days == null ? period : `${period} · arrows compare ${compare.days} matching covered days`;
  const compositions = element("div", undefined, "budget-breakdowns");
  for (const direction of ["expenses", "income"]) {
    compositions.append(budgetBreakdown(direction, data[direction], data.breakdown[direction]));
  }
  output.append(filters, element("p", caption, "budget-caption"), tiles, compositions);
  showBudgetAverages(data, output);
}

async function showBudgetCharts(data, output, cancelled) {
  const controls = element("div", undefined, "budget-chart-controls");
  const range = field("history", "Cash-flow history", {6: "6 months", 12: "12 months", all: "All months"}, data.history);
  range.querySelector("select").onchange = (event) => openView("budget", {
    account: data.account, month: data.month, history: event.target.value,
  });
  controls.append(range);
  const [monthly, daily, cumulative] = data.figures;
  const grid = element("div", undefined, "charts-grid budget-charts");
  output.append(controls, grid);

  const {start, end, income, expenses, net} = data.lifetime;
  const section = element("section", undefined, "budget-lifetime");
  section.append(element("h2", "All-time cash flow"),
    element("p", `Imported records from ${start} to ${end}`, "budget-caption"));
  const tiles = element("div", undefined, "tiles budget-metrics");
  showTiles(tiles, {
    "Total income": {value: euros.format(income)},
    "Total expenses": {value: euros.format(expenses)},
    "Total net cash flow": {value: euros.format(net)},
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

async function display() {
  const requestId = ++sequence;
  const [section, query] = location.hash.slice(1).split("?");
  const params = new URLSearchParams(query);
  const next = ["vehicle", "investments", "budget"].includes(section) ? section : "utilities";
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
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const title = next[0].toUpperCase() + next.slice(1);
  byId("page-title").textContent = title;
  byId("breadcrumb-section").textContent = title;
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
