// Rendering trial only. One synthetic, already eligible snapshot drives all six views.
const lw = window.LightweightCharts;
const positive = "#59d4c5", negative = "#f08082", labels = "#b7c8d9";
const precision = fixture.priceScale;
const buttons = [...document.querySelectorAll("button")];
let selected = "bid", handled = 0;
document.querySelector("#credit").innerHTML = lw
  ? '<a href="https://www.tradingview.com/">TradingView Lightweight Charts™ · Copyright (с) 2025 TradingView, Inc.</a>'
  : "Apache ECharts · Copyright 2017–2026 The Apache Software Foundation";

function check(value, message) {
  if (!value) throw Error(message);
}
function format(units) {
  return (units / 10 ** precision).toFixed(precision);
}
function integers(row) {
  return row[selected].map(value => {
    const units = Number(value);
    check(Number.isSafeInteger(units) && String(units) === value, "inexact price");
    return units;
  });
}
function lightweight(element) {
  const chart = lw.createChart(element, {
    layout: { background: { color: "#162130" }, textColor: labels, attributionLogo: false },
    timeScale: { visible: false }, rightPriceScale: { minimumWidth: 74 },
    grid: { vertLines: { visible: false }, horzLines: { color: "#243246" } },
    handleScroll: false, handleScale: false,
  });
  const series = chart.addSeries(lw.CandlestickSeries, {
    priceFormat: { type: "custom", minMove: 1, formatter: format },
    upColor: positive, downColor: negative, wickUpColor: positive, wickDownColor: negative,
    borderVisible: false, lastValueVisible: false, priceLineVisible: false,
  });
  function point(row) {
    const time = row.time;
    if (row.status === "GAP") return { time };
    const [open, high, low, close] = integers(row);
    return { time, open, high, low, close };
  }
  return {
    draw(rows, changes, reset) {
      if (reset) series.setData(rows.map(point));
      else changes.forEach(row => series.update(point(row)));
      if (reset || changes.length > 1) chart.timeScale().fitContent();
    },
    x: (_, time) => chart.timeScale().timeToCoordinate(time),
    inspect: () => {
      const { open, high, low, close } = series.data().at(-1);
      return [open, high, low, close];
    },
  };
}

function apache(element) {
  const chart = echarts.init(element, null, { renderer: "canvas" });
  chart.setOption({
    animation: false,
    grid: { left: 6, right: 74, top: 12, bottom: 12 },
    xAxis: { type: "category", show: false },
    yAxis: { scale: true, position: "right", minInterval: 1,
      axisLabel: { formatter: format, color: labels }, splitLine: { lineStyle: { color: "#243246" } } },
    series: [{ type: "candlestick", silent: true,
      itemStyle: { color: positive, color0: negative, borderColor: positive, borderColor0: negative } }],
  });
  function point(row) {
    if (row.status === "GAP") return ["-", "-", "-", "-"];
    const [open, high, low, close] = integers(row);
    return [open, close, low, high];
  }
  let data = [];
  return {
    draw(rows, changes, reset) {
      if (reset) data = rows.map(point);
      else data.splice(rows.length - changes.length, changes.length, ...changes.map(point));
      const axis = reset || changes.length > 1 ? { xAxis: { data: rows.map(r => String(r.time)) } } : {};
      chart.setOption({ ...axis, series: [{ data }] });
    },
    x: i => chart.convertToPixel({ xAxisIndex: 0 }, i),
    inspect: () => {
      const [open, close, low, high] = chart.getOption().series[0].data.at(-1);
      return [open, high, low, close];
    },
  };
}

function mount([clock, rows]) {
  const panel = document.createElement("section");
  panel.innerHTML = "<h2>" + clock + "<small></small><code></code></h2>" +
    '<div class="plot"><div class="chart"></div></div>';
  document.querySelector("main").append(panel);
  const area = panel.querySelector(".chart");
  const renderer = (lw ? lightweight : apache)(area);
  const gap = rows.findIndex(r => r.status === "GAP");
  const marker = document.createElement("span");
  if (gap >= 0) {
    marker.className = "gap";
    marker.textContent = "Gap";
    area.after(marker);
  }
  return (frame, reset, inspect) => {
    const changes = frame.updates[clock];
    for (const row of changes) {
      if (rows.at(-1).time === row.time) rows.pop();
      rows.push(row);
    }
    renderer.draw(rows, changes, reset);
    const last = rows.at(-1);
    panel.querySelector("small").textContent = last.status.toLowerCase();
    panel.querySelector("code").textContent = format(integers(last)[3]);
    if (gap >= 0) {
      const x = renderer.x(gap, rows[gap].time);
      check(Number.isFinite(x) && x > 0 && x < area.clientWidth, "missing gap");
      marker.style.left = x + "px";
    }
    if (inspect) {
      check(renderer.inspect().join() === integers(last).join(), "OHLC mismatch");
      check(area.querySelector("canvas")?.width > 0, "missing canvas");
    }
  };
}

const viewport = [innerWidth, innerHeight, devicePixelRatio];
const plots = Object.entries(fixture.history).map(mount);
buttons.forEach(button => button.onclick = () => {
  selected = button.textContent.toLowerCase();
  buttons.forEach(b => b.setAttribute("aria-pressed", String(b === button)));
  handled++;
});
function render(index, reset, inspect) {
  const frame = fixture.frames[index];
  document.querySelector("output").textContent = new Date(Number(BigInt(frame.cursor.availableUtcUs) / 1000n))
    .toISOString().slice(0,19) + "Z · #" + frame.cursor.sourceSequence;
  plots.forEach(plot => plot(frame, reset, inspect));
}

// Validate each projection before timing. Never use the hidden smoke run as timing evidence.
for (let i = 0; i < 10; i++) {
  if (i < 4) buttons[i % 3].click();
  render(i, i < 4, true);
}
handled = 0;
if (hiddenTrial) document.title = "armed";
else requestAnimationFrame(() => requestAnimationFrame(() => { document.title = "armed"; }));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
function summary(values) {
  values.sort((a,b) => a-b);
  return [values[49] / 2 + values[50] / 2, values[94]].map(x => +x.toFixed(2));
}

async function runTrial() {
  const started = performance.now(), update = [], paint = [];
  let late = 0;
  for (let i = 0; i < 100; i++) {
    const target = started + 100 * i;
    if (!hiddenTrial) await delay(Math.max(0, target - performance.now()));
    const start = performance.now();
    const change = i % 10 === 5;
    if (change) buttons[(1 + Math.floor(i / 10)) % 3].click();
    render(i + 10, change, hiddenTrial);
    update.push(performance.now() - start);
    if (!hiddenTrial) {
      await frame();
      await frame();
    }
    paint.push(performance.now() - start);
    if (change && performance.now() - target > 100) late++;
  }
  check(plots.length === 6 && !performance.getEntriesByType("resource").length, "external resource");
  check(viewport.join() === [innerWidth, innerHeight, devicePixelRatio].join(), "viewport changed");
  const stats = { viewport,
    rate: +(100000 / (performance.now() - started)).toFixed(2),
    update: summary(update), frames: summary(paint), missed: 10 - handled, late };
  document.title = "result " + JSON.stringify(stats);
}
