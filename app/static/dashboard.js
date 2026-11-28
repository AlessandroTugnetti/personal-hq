"use strict";

const byId = (id) => document.getElementById(id);
const defaults = {
  energy: {kind: "electricity"},
  bills: {kind: "electricity"},
  vehicle: {view: "overview"},
};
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
const range = byId("date-range");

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
    info.append(element("span", label, "stat-label"), element("strong", value, "stat-value"));
    tile.append(info);
    container.append(tile);
  }
}

function showDateRange(params) {
  range.hidden = current !== "bills";
  byId("range-start").value = params.get("start") ?? "";
  byId("range-end").value = params.get("end") ?? "";
  byId("range-error").hidden = true;
}

range.onchange = () => {
  const start = byId("range-start").value;
  const end = byId("range-end").value;
  const error = byId("range-error");
  error.hidden = !(start && end && start > end);
  error.textContent = error.hidden ? "" : "Through must be on or after From.";
  if (!error.hidden) return;
  const next = new URLSearchParams(activeParams);
  for (const [key, value] of [["start", start], ["end", end]]) {
    if (value) next.set(key, value);
    else next.delete(key);
  }
  openView(current, next);
};
range.onsubmit = (event) => event.preventDefault();

const utilityTabs = byId("utility-tabs");
for (const tab of utilityTabs.querySelectorAll("button")) {
  tab.onclick = () => {
    if (tab.dataset.view !== current) openView(tab.dataset.view, new URLSearchParams({kind: activeParams.get("kind")}));
  };
}

function selectControls(params) {
  const vehicle = current === "vehicle";
  const name = vehicle ? "view" : "kind";
  const choices = vehicle ? {overview: "Overview", fueling: "Fueling", maintenance: "Maintenance", tasks: "Tasks"}
    : {electricity: "Electricity", gas: "Gas"};
  const control = field(name, vehicle ? "View" : "Meter", choices, params.get(name));
  control.querySelector("select").onchange = (event) => {
    const next = new URLSearchParams(activeParams);
    next.set(name, event.target.value);
    openView(current, next);
  };
  return control;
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
    chart.toggleAttribute("aria-busy", Boolean(period));
    try {
      await renderDashboardCharts(chart, period ? [period.chart] : [], () => cancelled() || selectedPeriod !== period?.period);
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
    if (period.coverage_differs) comparison.append(element("span", "Reading coverage differs", "coverage-note"));
    tile.append(label, total, comparison);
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

function actions(params) {
  if (current === "energy") return [downloads({[params.get("kind")]: "Export readings"})];
  if (current === "bills") {
    const uploader = actionForm("Import a PDF invoice", [
      field("type", "Invoice type", {electricity: "Electricity supplier", sharing: "Energy sharing",
        gas: "Gas, auto-detect", "gas-settlement": "Gas annual settlement", "gas-advance": "Gas monthly advance"}, params.get("kind")),
      field("invoice", "PDF file", "file", "", true),
    ], (data) => {
      const file = data.get("invoice");
      return submitAction(data.get("type"), file, "application/pdf", file.name);
    });
    return [uploader, downloads({"electricity-invoices": "Export supplier bills", "sharing-invoices": "Export sharing bills",
      "gas-invoices": "Export gas bills", "gas-tariffs": "Export gas tariffs"})];
  }
  if (current === "vehicle") {
    const entries = [downloads({vehicle: "Export vehicle ledger"})];
    const view = params.get("view");
    const today = new Date().toLocaleDateString("sv-SE");
    const recordFields = () => [field("date", "Date", "date", today, true), field("odometer_km", "Odometer (km)", "number", "", true)];
    const form = (title, key, fields) => actionForm(title, fields,
      (data) => submitAction(key, JSON.stringify(Object.fromEntries(data))));
    if (view === "fueling" || view === "overview") {
      entries.unshift(form("Log fueling", "fueling", [...recordFields(),
        field("liters", "Litres", "number", "", true), field("total_cost", "Total (€)", "number", "", true),
        field("station_brand", "Station", "text"), field("notes", "Notes", "text")]));
    }
    if (view === "maintenance" || view === "overview") {
      entries.unshift(form("Log maintenance", "maintenance", [...recordFields(),
        field("subtype", "Service", "text", "", true), field("vendor_name", "Vendor", "text"),
        field("labor_cost", "Labour (€)", "number"), field("parts_cost", "Parts (€)", "number"), field("total_cost", "Total (€)", "number"),
        field("document_ref", "Reference", "text"), field("notes", "Notes", "text")]));
    }
    return entries;
  }
  return [];
}

function showTable({title, rows, total}, root) {
  if (!rows.length) return;
  const panel = element("details", undefined, "card data");
  panel.append(element("summary", `${title} (${total.toLocaleString()})`));
  if (total > rows.length) panel.append(element("p", `Showing the first ${rows.length} records`, "muted"));
  const wrap = element("div", undefined, "table-scroll");
  const table = element("table");
  const columns = Object.keys(rows[0]);
  const header = table.createTHead().insertRow();
  for (const column of columns) header.append(element("th", column.replaceAll("_", " ")));
  const body = table.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const column of columns) {
      const value = row[column];
      tr.insertCell().textContent = value == null ? "" : String(value);
    }
  }
  wrap.append(table);
  panel.append(wrap);
  root.append(panel);
}

function showTasks(tasks, root) {
  const panel = element("div", undefined, "card panel");
  panel.append(element("h2", "Vehicle tasks"));
  if (!tasks.length) panel.append(element("p", "No tasks in the vehicle ledger.", "muted"));
  for (const task of tasks) {
    const row = element("div", undefined, "task");
    const info = element("div");
    info.append(element("strong", task.task_name), element("p", [task.status, task.due_date?.slice(0, 10), task.Notes].filter(Boolean).join(" · "), "muted"));
    const toggle = button(task.completed ? "Reopen" : "Complete", async () => {
      toggle.disabled = true;
      try {
        await submitAction("tasks", JSON.stringify({record_type: task.record_type, record_id: String(task.record_id), completed: !task.completed}));
        note("Task updated.");
        await display();
      } catch (error) {
        note(error.message, true);
        toggle.disabled = false;
      }
    });
    row.append(info, toggle);
    panel.append(row);
  }
  root.append(panel);
}

async function display() {
  const requestId = ++sequence;
  const [section, query] = location.hash.slice(1).split("?");
  const params = new URLSearchParams(query);
  const next = section === "vehicle" ? "vehicle" : section === "bills" || params.get("view") === "bills" ? "bills" : "energy";
  if (next !== current || params.get("kind") !== activeParams?.get("kind") && params.has("kind")) selectedPeriod = undefined;
  current = next;
  for (const [key, value] of Object.entries(defaults[current])) if (!params.has(key)) params.set(key, value);
  activeParams = params;
  viewRequest?.abort();
  viewRequest = new AbortController();
  const vehicle = current === "vehicle";
  for (const link of byId("dashboard-bar").querySelectorAll("nav a")) {
    const active = link.hash === (vehicle ? "#vehicle" : "#utilities");
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const title = vehicle ? "Vehicle" : "Utilities";
  byId("page-title").textContent = title;
  byId("breadcrumb-section").textContent = title;
  byId("sync").hidden = current !== "energy";
  utilityTabs.hidden = vehicle;
  for (const tab of utilityTabs.querySelectorAll("button")) tab.setAttribute("aria-pressed", String(tab.dataset.view === current));
  const key = [current, params.get("kind"), params.get("view")].join("/");
  if (key !== controlKey) {
    controlKey = key;
    byId("controls").replaceChildren(selectControls(params));
    byId("actions").replaceChildren(...actions(params));
  }
  showDateRange(params);
  const output = byId("output");
  clearDashboardCharts(output);
  output.setAttribute("aria-busy", "true");
  byId("chart-status").textContent = "Loading records…";
  const cancelled = () => requestId !== sequence;
  try {
    const data = await api(`/api/view/${current}?${params}`, {signal: viewRequest.signal});
    if (cancelled()) return;
    if (data.message) output.append(element("p", data.message, "card panel"));
    if (current === "energy" && data.periods.length) await showConsumption(data, output, cancelled);
    if (cancelled()) return;
    if (data.metrics) {
      const tiles = element("div", undefined, "tiles");
      showTiles(tiles, data.metrics);
      output.append(tiles);
    }
    const figures = (data.figures ?? []).filter((figure) => figure.series.length);
    if (figures.length) {
      const grid = element("div", undefined, "charts-grid");
      output.append(grid);
      await renderDashboardCharts(grid, figures, cancelled);
    }
    if (cancelled()) return;
    for (const table of data.tables ?? []) showTable(table, output);
    if (data.tasks) showTasks(data.tasks, output);
    byId("chart-status").textContent = "Records loaded.";
  } catch (error) {
    if (!cancelled()) note(error.message, true);
  } finally {
    if (!cancelled()) output.setAttribute("aria-busy", "false");
  }
}

function openView(section, params) {
  note("");
  const next = new URLSearchParams(params);
  if (section === "bills") next.set("view", "bills");
  if (section === "energy") next.delete("view");
  const target = `#${section === "vehicle" ? "vehicle" : "utilities"}?${next}`;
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
  byId("sync").disabled = true;
  note("Refreshing readings…");
  try {
    await submitAction("refresh", "{}");
    note("Refresh complete.");
    await display();
  } catch (error) {
    note(error.message, true);
  } finally {
    byId("sync").disabled = false;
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
