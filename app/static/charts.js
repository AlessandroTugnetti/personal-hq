"use strict";

let chartLibrary;
let glossaryId = 0;
const charts = new Map();
const resizeCharts = new ResizeObserver((entries) => {
  for (const {target} of entries) charts.get(target)?.resize();
});
const amountFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
const euroTooltip = new Intl.NumberFormat(undefined, {style: "currency", currency: "EUR"});
const ratioTooltip = new Intl.NumberFormat(undefined, {style: "percent", maximumFractionDigits: 1});
const compactAmount = new Intl.NumberFormat(undefined, {notation: "compact", maximumFractionDigits: 1});

const priceFormat = new Intl.NumberFormat(undefined, {minimumFractionDigits: 3, maximumFractionDigits: 3});

const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function monthLabel(value) {
  const match = /^(\d{4})-(0[1-9]|1[0-2])(?:-\d{2})?(?:T.*)?$/.exec(value);
  return match ? `${match[1]} ${months[Number(match[2]) - 1]}` : value;
}

function clearDashboardCharts(container) {
  for (const [node, chart] of charts) {
    if (!container.contains(node)) continue;
    resizeCharts.unobserve(node);
    chart.dispose();
    charts.delete(node);
  }
  container.replaceChildren();
}

async function renderDashboardCharts(container, figures, cancelled) {
  clearDashboardCharts(container);
  if (!figures.length) return;
  chartLibrary ??= import("/static/vendor/echarts/echarts.js").catch((error) => {
    chartLibrary = undefined;
    throw error;
  });
  const library = await chartLibrary;
  if (cancelled()) return;
  for (const figure of figures) {
    const card = document.createElement("section");
    card.className = "card chart-card";
    const heading = document.createElement("h2");
    if (figure.glossary) {
      const info = document.createElement("button");
      info.className = "chart-title";
      info.type = "button";
      info.textContent = figure.title;
      const help = document.createElement("span");
      help.className = "chart-glossary";
      help.id = `chart-glossary-${++glossaryId}`;
      help.role = "tooltip";
      help.textContent = figure.glossary;
      info.setAttribute("aria-describedby", help.id);
      info.addEventListener("keydown", (event) => {
        if (event.key === "Escape") info.blur();
      });
      heading.append(info, help);
    } else heading.textContent = figure.title;
    const header = document.createElement("div");
    header.className = "chart-header";
    header.append(heading);
    card.append(header);
    const plot = document.createElement("div");
    plot.className = "plot";
    plot.setAttribute("role", "img");
    plot.setAttribute("aria-label", figure.title);
    card.append(plot);
    container.append(card);
    const chart = library.init(plot, null, {renderer: "canvas"});
    charts.set(plot, chart);
    const measures = figure.seriesPicker ? figure.series : figure.series.filter((series) => series.unit);
    if (measures.length) {
      const select = document.createElement("select");
      select.className = "chart-measure";
      select.setAttribute("aria-label", figure.seriesPicker || "Fueling measure");
      for (const [index, measure] of measures.entries()) {
        select.add(new Option(measure.name, index));
      }
      select.hidden = measures.length === 1;
      header.append(select);
      const showMeasure = () => {
        const series = measures[Number(select.value)];
        plot.setAttribute("aria-label", `${figure.title}, ${series.name}`);
        chart.setOption(chartOptions({...figure, series: [series], axes: series.unit ? [series.unit] : figure.axes}), {notMerge: true});
      };
      select.addEventListener("change", showMeasure);
      showMeasure();
    } else {
      chart.setOption(chartOptions(figure));
    }
    resizeCharts.observe(plot);
  }
}

function chartOptions(figure) {
  const unit = figure.series[0]?.unit;
  const timeline = figure.timeline;
  const dayLabel = (value) => new Date(value).toISOString().slice(0, 10);
  const shortMonth = new Intl.DateTimeFormat("en-GB", {month: "short", timeZone: "UTC"});
  const showDate = figure.day_ticks ? (value) => value.slice(8)
    : figure.month_ticks ? (value) => shortMonth.format(new Date(value + "-01")) : monthLabel;
  const pointerLabel = ({value}) => timeline ? dayLabel(value) : unit || figure.day_ticks ? value : monthLabel(value);
  const format = unit === "€/L" ? priceFormat : amountFormat;
  return {
  color: figure.budget ? ["#48d8b4", "#a497fd", "#f6b477"] : ["#41d9b6", "#9aabf1", "#ffbe72", "#f390a0", "#85c7ed", "#c6a8f7"],
  useUTC: Boolean(timeline),
  animationDuration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 280,
  textStyle: {fontFamily: "system-ui, sans-serif", color: "#a9b7c8"},
    grid: {left: 12, right: 14, top: figure.comparison ? 54 : 38, bottom: 20, outerBoundsMode: "same"},
  legend: figure.series.length > 1 ? {
      type: figure.comparison ? "plain" : "scroll", top: 0, left: 8, right: 8, icon: "roundRect",
    textStyle: {color: "#d0d9e6"}, pageTextStyle: {color: "#a9b7c8"},
  } : undefined,
  tooltip: {
    trigger: "axis", renderMode: "richText", confine: true, backgroundColor: "#182536",
    borderColor: "#35445a", textStyle: {color: "#edf2f7"},
    axisPointer: {label: {formatter: pointerLabel}},
    valueFormatter: (point) => {
        const value = Array.isArray(point) ? point[1] : point;
        if (value == null || value === "-") return "No reading";
        return unit ? `${format.format(value)} ${unit}` : format.format(value);
      },
  },
  xAxis: {
    type: timeline ? "time" : "category", data: timeline ? undefined : figure.categories,
    boundaryGap: timeline ? ["0%", "0%"] : figure.series.some((series) => series.type === "bar"),
    axisLabel: {hideOverlap: true, color: "#a9b7c8", formatter: timeline ? (value) => monthLabel(dayLabel(value)) : showDate},
    axisLine: {lineStyle: {color: "#3a4961"}},
    axisTick: {show: false},
    axisPointer: {lineStyle: {color: "#7585a0", type: "dashed"}, label: {formatter: pointerLabel}},
  },
  yAxis: figure.axes.map((axis, index) => ({
    type: "value", name: axis, nameTextStyle: {color: "#a9b7c8"},
    axisLabel: {color: "#a9b7c8", formatter: figure.budget ?
      (value) => `${compactAmount.format(value)}${index === 1 ? "%" : ""}` : undefined},
    splitLine: {show: index === 0, lineStyle: {color: "#29384c"}},
    min: figure.comparison ? 0 : undefined,
      max: figure.axisMaxima?.[index] ?? undefined,
  })),
  series: figure.series.map((series, index) => ({
    markLine: series.reference && figure.categories.length === 1 ? {
      data: [{yAxis: series.points[0]}], silent: true, symbol: "none", label: {show: false},
      lineStyle: {type: "dashed", opacity: series.opacity ?? 1},
    } : undefined,
    z: series.reference ? 1 : 3,
    name: series.name, type: series.type,
    data: timeline ? series.points.flatMap((value, i) => value == null ? [] : [[Date.parse(figure.categories[i]), value]]) : series.points,
    yAxisIndex: series.axis ?? 0, stack: series.stack ?? undefined,
    barMaxWidth: figure.budget ? 22 : 28,
    itemStyle: {color: series.color, borderRadius: series.type === "bar" ? [3, 3, 0, 0] : undefined},
    tooltip: figure.budget ? {valueFormatter: (value) => value == null || value === "-" ? "No data" :
      series.axis === 1 ? ratioTooltip.format(value / 100) : euroTooltip.format(value)} : undefined,
    step: series.step,
    showSymbol: false,
    lineStyle: {
      width: series.lineWidth ?? (series.reference ? 1 : index === 0 ? 3 : 2),
      color: series.color,
      type: series.reference || series.dashed ? "dashed" : "solid",
      opacity: series.opacity ?? 1,
    },
    areaStyle: (figure.comparison || (figure.day_ticks && series.type === "line")) && index === 0 ? {opacity: 0.12} : undefined,
  })),
  };
}
