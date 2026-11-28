"use strict";

const theme = getComputedStyle(document.documentElement);
const chartFont = theme.getPropertyValue("--font").trim();
const chartInk = theme.getPropertyValue("--text-secondary").trim();
const chartSurface = theme.getPropertyValue("--bg-surface").trim();
const chartGrid = "rgba(179,188,203,0.20)";
const chartAccent = theme.getPropertyValue("--primary").trim();
const chartAzure = theme.getPropertyValue("--azure").trim();
const chartColors = {
  "#1f3a93": chartAccent, "#163c8a": chartAccent, "#ff7f11": "#f4aa72", "#ff6f00": "#f4aa72",
  "#2b9348": "#9cce87", "#137547": "#9cce87", "#d62828": "#ff8786", "#b71c1c": "#ff8786",
  "#b5179e": "#e995c1", "#c2185b": "#e995c1", "#6a4c93": "#b6a6ed", "#6a1b9a": "#b6a6ed",
  "#f4b400": "#eccc76", "#118ab2": chartAzure, "#00bcd4": "#73d8ea", "#5b6ee1": "#a3adff",
  "#0d47a1": "#a3adff", "#283593": "#a3adff", "#8c564b": "#d9a594", "#8d5524": "#d5b783",
  "#8b5e34": "#d5b783", "#6d4c41": "#d9a594", "#c1121f": "#ff8786", "#9b2226": "#ff8786",
};
const chartColor = (color) => Array.isArray(color) ? color.map(chartColor)
  : typeof color === "string" ? chartColors[color.toLowerCase()] ?? color : color;

function chartTrace(source, title) {
  const trace = {...source};
  if (source.type === "scattergl") trace.type = "scatter";
  if (source.line?.color) trace.line = {...source.line, color: chartColor(source.line.color)};
  if (source.marker?.color) trace.marker = {...source.marker, color: chartColor(source.marker.color)};
  if (source.fill === "tozeroy" && source.fillcolor === "rgba(53,91,79,0.08)") {
    trace.fillcolor = "rgba(26,187,156,0.20)";
    trace.fillgradient = {type: "vertical", colorscale: [
      [0, "rgba(26,187,156,0.02)"], [1, "rgba(26,187,156,0.36)"],
    ]};
  }
  if (source.type === "heatmap") {
    const exceedance = /exceedance/i.test(title);
    trace.colorscale = exceedance
      ? [[0, "#242d43"], [.38, "#86514a"], [.72, "#ed8b62"], [1, "#ffe0a2"]]
      : [[0, "#253248"], [.32, "#25557d"], [.68, "#1abb9c"], [1, "#bffbe4"]];
    trace.colorbar = {...source.colorbar, thickness: 11, outlinewidth: 0, tickfont: {size: 11}};
    trace.xgap = 1;
    trace.ygap = 1;
  }
  return trace;
}

function chartLayout(source, heatmap, cardWidth) {
  // Render the title as a heading and let the card set the plot size.
  const {title, height, width, ...layout} = source;
  Object.assign(layout, {
    autosize: true,
    paper_bgcolor: chartSurface,
    plot_bgcolor: chartSurface,
    margin: {l: 44, r: 22, t: 18, b: heatmap ? 42 : 75},
    font: {...source.font, family: chartFont, color: chartInk, size: 11},
    colorway: [chartAccent, chartAzure, "#f4aa72", "#b6a6ed", "#9cce87", "#ff8786"],
    hoverlabel: {bgcolor: "#253248", bordercolor: "#50627b", font: {family: chartFont, color: "#f4f7fc", size: 12}},
    hoverdistance: 22,
    legend: {...source.legend, orientation: "h", x: 0, y: -0.23, xanchor: "left", yanchor: "top",
      bgcolor: "transparent", font: {size: 11, color: chartInk}},
  });
  for (const [key, axis] of Object.entries(source)) {
    if (!/^[xy]axis\d*$/.test(key)) continue;
    const vertical = key.startsWith("y");
    const styled = {...axis, automargin: true, showline: !vertical && !heatmap,
      showgrid: !heatmap && vertical && !axis.overlaying && axis.showgrid !== false,
      linecolor: chartGrid, gridcolor: chartGrid, griddash: "dot", zerolinecolor: chartGrid,
      tickfont: {...axis.tickfont, size: 11, color: chartInk},
      title: axis.title ? {...axis.title, font: {size: 12, color: chartInk}} : undefined};
    if (!vertical && !heatmap && !axis.tickvals) {
      styled.nticks = cardWidth < 500 ? 5 : 8;
      styled.showspikes = true;
      styled.spikecolor = "#8a9db5";
      styled.spikedash = "dot";
      styled.spikemode = "across";
      styled.spikesnap = "hovered data";
    }
    if (vertical && !heatmap && axis.tickmode === "array" && !axis.tickformat) styled.tickformat = ",.4~g";
    // The older layout reserved part of this axis for the chart title.
    if (styled.domain?.[0] === 0 && styled.domain[1] === 0.78) styled.domain = [0, 1];
    layout[key] = styled;
  }
  if (source.shapes) {
    layout.shapes = source.shapes.map((shape) => shape.line?.color
      ? {...shape, line: {...shape.line, color: chartColor(shape.line.color)}} : shape);
  }
  if (source.annotations) {
    layout.annotations = source.annotations.map((annotation) => ({
      ...annotation, font: {...annotation.font, color: chartInk},
    }));
  }
  return layout;
}

function chartCard(title) {
  const card = document.createElement("figure");
  const caption = document.createElement("figcaption");
  caption.className = "chart-header";
  const heading = document.createElement("h2");
  heading.className = "card-title";
  heading.textContent = title;
  caption.append(heading);
  const canvas = document.createElement("div");
  canvas.className = "plot";
  card.append(caption, canvas);
  return card;
}

const chartResize = new ResizeObserver((entries) => {
  for (const {target, contentRect} of entries) {
    if (contentRect.width && target.classList.contains("js-plotly-plot")) {
      window.Plotly.Plots.resize(target).catch(() => {});
    }
  }
});

async function renderDashboardCharts(grid, figures, canceled, range) {
  const reusable = new Map([...grid.children].map((card) => [card.dataset.title, card]));
  for (const [index, figure] of figures.entries()) {
    if (canceled()) return;
    const title = figure.layout?.title?.text ?? "Chart";
    const heatmap = figure.data.some((trace) => trace.type === "heatmap");
    const card = reusable.get(title) ?? chartCard(title);
    reusable.delete(title);
    card.dataset.title = title;
    card.className = index === 0 || heatmap ? "card chart chart--wide" : "card chart";
    if (grid.children[index] !== card) grid.insertBefore(card, grid.children[index] ?? null);
    const caption = card.querySelector("figcaption");
    if (index === 0 && range && range.parentElement !== caption) caption.append(range);
    const plot = card.querySelector(".plot");
    await window.Plotly.react(plot, figure.data.map((trace) => chartTrace(trace, title)),
      chartLayout(figure.layout ?? {}, heatmap, card.clientWidth), {
        responsive: true, displaylogo: false, displayModeBar: "hover", showSendToCloud: false,
        modeBarButtons: [["toImage", "zoom2d", "pan2d", "resetScale2d"]],
      });
    chartResize.observe(plot);
  }
  for (const card of reusable.values()) {
    const plot = card.querySelector(".plot");
    chartResize.unobserve(plot);
    window.Plotly.purge(plot);
    card.remove();
  }
}
