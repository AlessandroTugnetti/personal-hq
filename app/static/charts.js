"use strict";

let chartLibrary;
const charts = new Map();
const resizeCharts = new ResizeObserver((entries) => {
  for (const {target} of entries) charts.get(target)?.resize();
});
const amountFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});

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
    const palette = ["#41d9b6", "#9aabf1", "#ffbe72", "#f390a0", "#85c7ed", "#c6a8f7"];
    const card = document.createElement("section");
    card.className = "card chart-card";
    const heading = document.createElement("h2");
    heading.textContent = figure.title;
    card.append(heading);
    const plot = document.createElement("div");
    plot.className = "plot";
    plot.setAttribute("role", "img");
    plot.setAttribute("aria-label", figure.title);
    card.append(plot);
    container.append(card);
    const chart = library.init(plot, null, {renderer: "canvas"});
    charts.set(plot, chart);
    chart.setOption({
      color: palette,
      animationDuration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 280,
      textStyle: {fontFamily: "system-ui, sans-serif", color: "#a9b7c8"},
      grid: {left: 12, right: 14, top: 38, bottom: 20, outerBoundsMode: "same"},
      legend: figure.series.length > 1 ? {
        type: "scroll", top: 0, left: 8, right: 8, icon: "roundRect",
        textStyle: {color: "#d0d9e6"}, pageTextStyle: {color: "#a9b7c8"},
      } : undefined,
      tooltip: {
        trigger: "axis", renderMode: "richText", confine: true, backgroundColor: "#182536",
        borderColor: "#35445a", textStyle: {color: "#edf2f7"},
        valueFormatter: (value) => value == null || value === "-" ? "No reading" : amountFormat.format(value),
      },
      xAxis: {
        type: "category", data: figure.categories,
        boundaryGap: figure.series.some((series) => series.type === "bar"),
        axisLabel: {hideOverlap: true, color: "#a9b7c8"},
        axisLine: {lineStyle: {color: "#3a4961"}},
        axisTick: {show: false},
        axisPointer: {lineStyle: {color: "#7585a0", type: "dashed"}},
      },
      yAxis: figure.axes.map((axis, index) => ({
        type: "value", name: axis, nameTextStyle: {color: "#a9b7c8"},
        axisLabel: {color: "#a9b7c8"},
        splitLine: {show: index === 0, lineStyle: {color: "#29384c"}},
      })),
      series: figure.series.map((series, index) => ({
        name: series.name, type: series.type, data: series.points,
        yAxisIndex: series.axis ?? 0, stack: series.stack ?? undefined,
        barMaxWidth: 28, itemStyle: series.type === "bar" ? {borderRadius: [3, 3, 0, 0]} : undefined,
        showSymbol: series.points.filter((point) => point != null).length <= 31 || figure.comparison,
        symbol: "circle", symbolSize: 5,
        lineStyle: {width: index === 0 ? 3 : 2, type: figure.comparison && index > 0 ? "dashed" : "solid"},
        areaStyle: figure.comparison && index === 0 ? {opacity: 0.12} : undefined,
      })),
    });
    resizeCharts.observe(plot);
  }
}
