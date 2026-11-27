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
let sequence = 0;
let ownerKey;
const ownerStorage = "utilities.owner";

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
    const tile = element("article", undefined, "tile");
    tile.append(element("small", label), element("strong", value));
    container.append(tile);
  }
}

async function meterStatus() {
  const {meters} = await api("/api/view/status");
  if (current === "energy") {
    showTiles(byId("meter-status"), Object.fromEntries(Object.entries(meters).map(([kind, info]) => [
      kind === "electricity" ? "Electricity" : "Gas",
      info.through ? `Through ${info.through}` : info.configured ? "Ready to sync" : "No readings yet",
    ])));
  }
}

function addDateFields(form, values) {
  form.append(field("start", "From", "date", values.get("start")),
              field("end", "Through", "date", values.get("end")));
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
  const form = element("form", undefined, "panel");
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
    else addDateFields(form, params);
    if (mode !== "overview") add("resolution", "Resolution", {"15min": "15 minutes", hour: "Hourly"});
    if (mode !== "heatmaps") add("style", "Chart", {line: "Line", bar: "Bar"});
    if (mode === "intraday") add("summary", "Profile", {overlay: "Overlay", mean: "Average", median: "Median", sum: "Sum"});
    if (mode === "heatmaps") {
      add("aggregate", "Aggregation", {mean: "Mean", median: "Median", sum: "Sum", min: "Minimum", max: "Maximum"});
      if (params.get("kind") === "electricity") {
        add("exceedance", "Exceedance", {count: "Count", average_magnitude: "Average magnitude", share: "Share"});
      }
    }
  } else if (current === "bills") {
    addDateFields(form, params);
  } else if (current === "vehicle") {
    add("view", "View", {overview: "Overview", fueling: "Fueling", maintenance: "Maintenance", tasks: "Tasks"});
  }
  function nextValues(resetMetric = false) {
    const next = new URLSearchParams(new FormData(form));
    if (resetMetric) next.delete("metric");
    return next;
  }
  for (const name of ["kind", "view", "period"]) {
    if (form.elements[name]) form.elements[name].onchange = () => openView(current, nextValues(name === "kind"));
  }
  form.append(element("button", "Apply"));
  form.onsubmit = (event) => {
    event.preventDefault();
    openView(current, nextValues());
  };
  return form;
}

async function submitAction(name, body, contentType = "application/json", filename = null) {
  const headers = {"Content-Type": contentType, "X-Utilities-Action": "dashboard"};
  if (filename) headers["X-Utilities-Filename"] = filename.replace(/[^a-zA-Z0-9._ -]/g, "_");
  return api(`/api/write/${name}`, {method: "POST", headers, body});
}

function actionForm(title, fields, action) {
  const outer = element("details", undefined, "panel");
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
  if (current === "energy") return [downloads({electricity: "Export electricity CSV", gas: "Export gas CSV"})];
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
  const panel = element("details", undefined, "data");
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
  const panel = element("div", undefined, "panel");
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
  current = Object.hasOwn(sectionInfo, section) ? section : "energy";
  const params = new URLSearchParams(query);
  for (const [key, value] of Object.entries(defaults[current])) if (!params.has(key)) params.set(key, value);
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === `#${current}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  [byId("page-title").textContent, byId("page-description").textContent] = sectionInfo[current];
  byId("sync").hidden = current !== "energy";
  const output = byId("output");
  output.setAttribute("aria-busy", "true");
  for (const chart of output.querySelectorAll(".js-plotly-plot")) window.Plotly?.purge(chart);
  output.replaceChildren(element("p", "Loading…", "muted"));
  byId("meter-status").replaceChildren();
  byId("controls").replaceChildren(selectControls(params, {}));
  byId("actions").replaceChildren(...actions(params));
  if (current === "energy") meterStatus().catch(() => {});
  try {
    const data = await api(`/api/view/${current}?${params}`);
    if (requestId !== sequence) return;
    byId("controls").replaceChildren(selectControls(params, data));
    output.replaceChildren();
    if (data.message) output.append(element("p", data.message, "panel"));
    if (data.metrics && current !== "energy") {
      const tiles = element("div", undefined, "tiles");
      showTiles(tiles, data.metrics);
      output.append(tiles);
    }
    for (const fig of data.figures ?? []) {
      if (!fig.data.length) continue;
      const chart = element("div", undefined, "chart");
      output.append(chart);
      await window.Plotly.newPlot(chart, fig.data, fig.layout, {
        responsive: true, displaylogo: false, showSendToCloud: false,
      });
      if (requestId !== sequence) return;
    }
    for (const table of data.tables ?? []) showTable(table, output);
    if (data.tasks) showTasks(data.tasks, output);
  } catch (error) {
    if (requestId === sequence) output.replaceChildren(element("p", error.message, "panel error"));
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
    if (!ownerKey || !(await authorizedRequest("/api/view/status")).ok) {
      byId("authorization-status").textContent = "This browser is locked. Open the dashboard from its installer to authorize this browser.";
      return;
    }
    if (pending) localStorage.setItem(ownerStorage, pending);
    byId("authorize").hidden = true;
    byId("dashboard-bar").hidden = false;
    byId("dashboard-content").hidden = false;
    window.addEventListener("hashchange", display);
    await display();
  } catch {
    byId("authorization-status").textContent = "The dashboard could not authorize this browser. Allow local website storage and open it from the installer again.";
  }
}

start();
