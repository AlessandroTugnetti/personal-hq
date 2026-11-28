"use strict";

const byId = (id) => document.getElementById(id);
const sectionInfo = {
  energy: ["Energy", "Leneda electricity and gas readings"],
  bills: ["Bills", "Electricity, sharing, and gas invoices"],
  vehicle: ["Vehicle", "Mileage, fuel, maintenance, and due dates"],
};
const defaults = {
  energy: {kind: "electricity", view: "overview"},
  bills: {kind: "electricity"},
  vehicle: {view: "overview"},
};
let current;
let activeParams;
let meterStatus = {};
let meterKey;
let controlKey;
let viewRequest;
let pendingRender = Promise.resolve();
let renderedSection;
let sequence = 0;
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

function statIcon(icon, color) {
  const badge = element("span", undefined, `stat-icon ${color}`);
  badge.setAttribute("aria-hidden", "true");
  badge.append(element("span", undefined, `icon icon-${icon}`));
  return badge;
}

function showTiles(container, tiles, icons = []) {
  container.replaceChildren();
  for (const [index, [label, value]] of Object.entries(tiles).entries()) {
    const tile = element("article", undefined, "card stat");
    if (icons[index]) tile.append(statIcon(...icons[index]));
    const info = element("div", undefined, "stat-content");
    info.append(element("span", label, "stat-label"), element("strong", value, "stat-value"));
    tile.append(info);
    container.append(tile);
  }
}

function showReadingSummary(summary) {
  const container = byId("range-stats");
  if (!summary) {
    container.replaceChildren();
    return;
  }
  const number = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
  const format = (value) => [number.format(value), summary.unit].filter(Boolean).join(" ");
  showTiles(container, {
    Readings: number.format(summary.count),
    "Average reading": format(summary.average),
    "Peak reading": format(summary.peak),
  }, [["bills", "teal"], ["bars", "blue"], ["energy", "yellow"]]);
}

function showMeters(meters, params) {
  const container = byId("meter-status");
  container.replaceChildren();
  byId("meter-panel").hidden = !Object.keys(meters).length;
  const dateFormat = new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeZone: "UTC"});
  for (const [kind, info] of Object.entries(meters)) {
    const isElectric = kind === "electricity";
    const tile = element("button", undefined, "meter");
    tile.type = "button";
    tile.setAttribute("aria-pressed", String(params.get("kind") === kind));
    const detail = info.through ? `${dateFormat.format(new Date(info.through))} · ${info.records.toLocaleString()} readings`
      : info.configured ? "Ready to refresh" : "Import readings or configure Leneda";
    const infoBlock = element("span");
    infoBlock.append(element("strong", isElectric ? "Electricity" : "Gas", "meter-name"),
      element("small", detail, "meter-detail"));
    tile.append(statIcon(isElectric ? "energy" : "gas", isElectric ? "teal" : "yellow"), infoBlock);
    tile.onclick = () => {
      if (params.get("kind") === kind) return;
      const next = new URLSearchParams(activeParams);
      next.set("kind", kind);
      next.delete("metric");
      openView("energy", next);
    };
    container.append(tile);
  }
}

function presetRange(days) {
  const latest = meterStatus[activeParams.get("kind")]?.through;
  if (!days || !latest) return ["", ""];
  const first = new Date(latest);
  first.setUTCDate(first.getUTCDate() - days + 1);
  return [first.toISOString().slice(0, 10), latest];
}

function showDateRange(params) {
  const visible = current === "bills" || (current === "energy" && ["overview", "heatmaps"].includes(params.get("view")));
  range.hidden = !visible;
  byId("range-error").hidden = true;
  if (!visible) return;
  const start = params.get("start") || "";
  const end = params.get("end") || "";
  byId("range-start").value = start;
  byId("range-end").value = end;
  let preset = false;
  for (const shortcut of byId("range-presets").querySelectorAll("button")) {
    const days = Number(shortcut.dataset.days);
    const [first, last] = presetRange(days);
    shortcut.hidden = Boolean(days && (current !== "energy" || !last));
    const selected = !shortcut.hidden && first === start && last === end;
    shortcut.setAttribute("aria-pressed", String(selected));
    shortcut.classList.toggle("active", selected);
    preset ||= selected;
  }
  if (!preset && (start || end)) byId("custom-range").open = true;
}

function changeRange(start, end) {
  const error = byId("range-error");
  const reversed = Boolean(start && end && start > end);
  error.hidden = !reversed;
  error.textContent = reversed ? "Through must be on or after From." : "";
  if (reversed) return;
  const next = new URLSearchParams(activeParams);
  for (const [key, value] of [["start", start], ["end", end]]) {
    if (value) next.set(key, value);
    else next.delete(key);
  }
  openView(current, next);
}

byId("date-range").onchange = () => changeRange(byId("range-start").value, byId("range-end").value);
byId("date-range").onsubmit = (event) => event.preventDefault();
for (const shortcut of byId("range-presets").querySelectorAll("button")) {
  shortcut.onclick = () => changeRange(...presetRange(Number(shortcut.dataset.days)));
}

function addAnchors(form, values) {
  const anchors = values.getAll("anchor");
  const more = button("Add a date", () => {
    const count = form.querySelectorAll('[name="anchor"]').length;
    if (count < 6) form.insertBefore(field("anchor", `Date ${count + 1}`, "date"), more);
    more.disabled = count >= 5;
  });
  for (const [index, value] of (anchors.length ? anchors : [""]).entries()) {
    form.append(field("anchor", `Date ${index + 1}`, "date", value));
  }
  if (anchors.length < 6) form.append(more);
}

function selectControls(params, payload) {
  const form = element("form", undefined, "card panel filter-panel");
  form.setAttribute("aria-label", "Chart filters");
  const add = (key, label, choices) => form.append(field(key, label, choices, params.get(key) ?? Object.keys(choices)[0]));
  const mode = params.get("view");
  if (current === "energy" || current === "bills") {
    add("kind", "Meter", {electricity: "Electricity", gas: "Gas"});
  }
  if (current === "energy") {
    add("view", "View", {overview: "Overview", comparison: "Period comparison", intraday: "Daily profiles", heatmaps: "Heatmaps"});
    if (Object.keys(payload.metrics ?? {}).length) {
      form.append(field("metric", "Metric", payload.metrics, params.get("metric") || payload.metric));
    }
    if (mode === "comparison") add("period", "Group by", {month: "Month", day: "Day", week: "Week", year: "Year"});
    if (mode === "comparison" || mode === "intraday") addAnchors(form, params);
    if (mode !== "overview") add("resolution", "Resolution", {"15min": "15 minutes", hour: "Hourly"});
    if (mode !== "heatmaps") add("style", "Chart", {line: "Line", bar: "Bar"});
    if (mode === "intraday") add("summary", "Profile", {overlay: "Overlay", mean: "Average", median: "Median", sum: "Sum"});
    if (mode === "heatmaps") {
      add("aggregate", "Aggregation", {mean: "Mean", median: "Median", sum: "Sum", min: "Minimum", max: "Maximum"});
      if (params.get("kind") === "electricity") {
        add("exceedance", "Exceedance", {count: "Count", average_magnitude: "Average magnitude", share: "Share"});
      }
    }
  } else if (current === "vehicle") {
    add("view", "View", {overview: "Overview", fueling: "Fueling", maintenance: "Maintenance", tasks: "Tasks"});
  }
  form.onchange = (event) => {
    const value = new FormData(form);
    const next = new URLSearchParams([...value].filter(([, entry]) => entry));
    for (const key of ["start", "end"]) {
      if (activeParams.has(key)) next.set(key, activeParams.get(key));
    }
    if (event.target.name === "kind") next.delete("metric");
    openView(current, next);
  };
  form.onsubmit = (event) => event.preventDefault();
  return form;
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
  if (current === "energy") return [downloads({electricity: "Electricity CSV", gas: "Gas CSV"})];
  if (current === "bills") {
    const uploader = actionForm("Import a PDF invoice", [
      field("type", "Invoice type", {electricity: "Electricity supplier", sharing: "Energy sharing",
        gas: "Gas, auto-detect", "gas-settlement": "Gas annual settlement", "gas-advance": "Gas monthly advance"}, "electricity"),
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
  const nextSection = Object.hasOwn(sectionInfo, section) ? section : "energy";
  const sectionChanged = current !== nextSection;
  current = nextSection;
  const params = new URLSearchParams(query);
  for (const [key, value] of Object.entries(defaults[current])) if (!params.has(key)) params.set(key, value);
  activeParams = params;
  viewRequest?.abort();
  viewRequest = new AbortController();
  for (const link of byId("dashboard-bar").querySelectorAll("nav a")) {
    const active = link.hash === `#${current}`;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  [byId("page-title").textContent, byId("page-description").textContent] = sectionInfo[current];
  byId("breadcrumb-section").textContent = sectionInfo[current][0];
  byId("sync").hidden = current !== "energy";
  const output = byId("output");
  output.classList.toggle("pending-section", Boolean(renderedSection && renderedSection !== current));
  output.setAttribute("aria-busy", "true");
  byId("chart-status").textContent = "Updating charts…";
  if (sectionChanged) byId("custom-range").open = false;
  showDateRange(params);
  const rangeHome = byId("range-home");
  if (sectionChanged || range.hidden) {
    if (range.parentElement !== rangeHome) rangeHome.append(range);
  }
  if (sectionChanged || params.get("view") !== "overview") showReadingSummary();
  const nextMeterKey = current === "energy" ? params.get("kind") : "";
  if (nextMeterKey !== meterKey) {
    meterKey = nextMeterKey;
    showMeters(nextMeterKey ? meterStatus : {}, params);
  }
  const controls = byId("controls");
  if (sectionChanged) {
    controlKey = undefined;
    controls.replaceChildren(selectControls(params, {}));
  }
  const options = new URLSearchParams(params);
  options.delete("start");
  options.delete("end");
  options.sort();
  const nextControlKey = `${current}?${options}`;
  if (sectionChanged || nextControlKey !== controlKey) {
    byId("actions").replaceChildren(...actions(params));
  }
  try {
    const data = await api(`/api/view/${current}?${params}`, {signal: viewRequest.signal});
    if (requestId !== sequence) return;
    if (nextControlKey !== controlKey) {
      controlKey = nextControlKey;
      controls.replaceChildren(selectControls(params, data));
    }
    pendingRender = pendingRender.catch(() => {}).then(async () => {
      if (requestId !== sequence) return;
      let grid = output.querySelector(".charts-grid");
      if (!grid) {
        grid = element("div", undefined, "charts-grid");
        output.append(grid);
      }
      const figures = (data.figures ?? []).filter((figure) => figure.data.length);
      const chartRange = figures.length && !range.hidden ? range : null;
      if (!chartRange && range.parentElement !== rangeHome) rangeHome.append(range);
      await renderDashboardCharts(grid, figures, () => requestId !== sequence, chartRange);
      if (requestId !== sequence) return;
      showReadingSummary(data.reading_summary);
      for (const child of [...output.children]) if (child !== grid) child.remove();
      if (data.message) output.prepend(element("p", data.message, "card panel"));
      if (data.metrics && current !== "energy") {
        const tiles = element("div", undefined, "tiles");
        showTiles(tiles, data.metrics);
        output.prepend(tiles);
      }
      for (const table of data.tables ?? []) showTable(table, output);
      if (data.tasks) showTasks(data.tasks, output);
      renderedSection = nextSection;
      output.classList.remove("pending-section");
    });
    await pendingRender;
    if (requestId === sequence) byId("chart-status").textContent = "Charts updated.";
  } catch (error) {
    if (requestId === sequence) {
      note(error.message, true);
      byId("chart-status").textContent = "";
    }
  } finally {
    if (requestId === sequence) output.setAttribute("aria-busy", "false");
  }
}

function openView(section, params) {
  note("");
  const target = `#${section}?${params}`;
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
    ({meters: meterStatus} = await api("/api/view/status"));
    meterKey = undefined;
    controlKey = undefined;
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
    ({meters: meterStatus} = await status.json());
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
