<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import * as echarts from "echarts";

const props = defineProps({
  bars: { type: Array, default: () => [] },
  trades: { type: Array, default: () => [] },
  day: { type: String, default: "" },
  vwap: { type: String, default: "none" },
  showLevels: { type: Boolean, default: false },
});

const { t, locale } = useI18n();
const host = ref(null);
let chart;

const dayBars = computed(() => props.bars.filter((bar) => bar[0] === props.day));
const indexOf = computed(() => {
  const map = new Map();
  props.bars.forEach((bar, index) => map.set(index, bar));
  return map;
});

function timeOf(index) {
  const bar = indexOf.value.get(index);
  if (!bar || bar[0] !== props.day) return null;
  return bar[1];
}

function draw() {
  if (!chart) return;
  const rows = dayBars.value;
  if (!rows.length) {
    chart.clear();
    return;
  }
  const times = rows.map((bar) => bar[1]);
  const candles = rows.map((bar) => [bar[2], bar[5], bar[4], bar[3]]);
  const vwapColumns = { stored: 6, causal: 7, same_session: 8, expanding_legacy: 9 };
  const vwapIndex = Object.prototype.hasOwnProperty.call(vwapColumns, props.vwap) ? vwapColumns[props.vwap] : null;
  const vwap = vwapIndex == null ? [] : rows.map((bar) => bar[vwapIndex]);
  const dayTrades = props.trades.filter((trade) => trade.date === props.day);
  const longEntries = [];
  const shortEntries = [];
  const exits = [];
  const levels = [];
  let min = Math.min(...rows.map((bar) => bar[4]));
  let max = Math.max(...rows.map((bar) => bar[3]));
  for (const trade of dayTrades) {
    const entryTime = timeOf(trade.entryIdx);
    const exitTime = timeOf(trade.exitIdx);
    if (entryTime) {
      const point = [entryTime, trade.entry];
      if (trade.side === "short") shortEntries.push(point);
      else longEntries.push(point);
      min = Math.min(min, trade.entry);
      max = Math.max(max, trade.entry);
    }
    if (exitTime) {
      exits.push([exitTime, trade.exit]);
      min = Math.min(min, trade.exit);
      max = Math.max(max, trade.exit);
    }
    if (props.showLevels && entryTime && exitTime && trade.stopLevel != null) {
      levels.push([
        { coord: [entryTime, trade.stopLevel], lineStyle: { color: "#8d2f2f", type: "dashed", width: 1 } },
        { coord: [exitTime, trade.stopLevel] },
      ]);
      levels.push([
        { coord: [entryTime, trade.targetLevel], lineStyle: { color: "#1d5c45", type: "dashed", width: 1 } },
        { coord: [exitTime, trade.targetLevel] },
      ]);
      min = Math.min(min, trade.stopLevel, trade.targetLevel);
      max = Math.max(max, trade.stopLevel, trade.targetLevel);
    }
  }
  const pad = Math.max((max - min) * 0.08, 0.2);
  const yMin = Math.floor((min - pad) * 20) / 20;
  const yMax = Math.ceil((max + pad) * 20) / 20;
  const series = [
    {
      name: t("chart.price"),
      type: "candlestick",
      data: candles,
      itemStyle: {
        color: "#1d5c45",
        color0: "#8d2f2f",
        borderColor: "#1d5c45",
        borderColor0: "#8d2f2f",
      },
      markLine: levels.length ? { symbol: ["none", "none"], data: levels, silent: true } : undefined,
    },
    {
      name: t("chart.entry"),
      type: "scatter",
      data: longEntries,
      symbol: "triangle",
      symbolSize: 14,
      itemStyle: { color: "#1d5c45" },
      z: 6,
    },
    {
      name: t("side.short"),
      type: "scatter",
      data: shortEntries,
      symbol: "triangle",
      symbolRotate: 180,
      symbolSize: 14,
      itemStyle: { color: "#3d4c8a" },
      z: 6,
    },
    {
      name: t("chart.exit"),
      type: "scatter",
      data: exits,
      symbol: "circle",
      symbolSize: 10,
      itemStyle: { color: "#1b1914" },
      z: 6,
    },
  ];
  if (vwapIndex != null) {
    series.push({
      name: "VWAP",
      type: "line",
      data: vwap,
      showSymbol: false,
      color: "#9a6b12",
      lineStyle: { color: "#9a6b12", width: 1.4 },
    });
  }
  chart.setOption({
    animation: false,
    legend: { top: 0, type: "scroll" },
    tooltip: {
      trigger: "axis",
      formatter(params) {
        const items = Array.isArray(params) ? params : [params];
        const lines = [items[0]?.axisValueLabel || ""];
        for (const item of items) {
          const raw = item.data;
          let text = "";
          if (item.seriesType === "candlestick" && Array.isArray(raw)) {
            const nums = raw.filter((value) => typeof value === "number");
            const [open, close, low, high] = nums.slice(-4);
            if ([open, close, low, high].every((value) => value != null)) {
              text = `O ${open.toFixed(2)}  H ${high.toFixed(2)}  L ${low.toFixed(2)}  C ${close.toFixed(2)}`;
            }
          } else if (Array.isArray(raw)) {
            const price = raw.findLast?.((value) => typeof value === "number") ?? raw.filter((value) => typeof value === "number").at(-1);
            if (price != null) text = Number(price).toFixed(2);
          } else if (typeof raw === "number") {
            text = raw.toFixed(2);
          }
          if (text) lines.push(`${item.marker || ""}${item.seriesName}: ${text}`);
        }
        return lines.join("<br/>");
      },
    },
    grid: { left: 64, right: 18, top: 42, bottom: 52 },
    xAxis: { type: "category", data: times, axisLabel: { hideOverlap: true } },
    yAxis: {
      scale: true,
      min: yMin,
      max: yMax,
      axisLabel: { formatter: (value) => Number(value).toFixed(2) },
    },
    dataZoom: [{ type: "inside" }, { type: "slider", height: 18, bottom: 8 }],
    series,
  }, true);
}

function resize() { chart?.resize(); }

onMounted(() => {
  chart = echarts.init(host.value);
  draw();
  window.addEventListener("resize", resize);
});

onBeforeUnmount(() => {
  window.removeEventListener("resize", resize);
  chart?.dispose();
});

watch(() => [props.day, props.trades, props.vwap, props.showLevels, props.bars.length, locale.value], draw);
</script>

<template>
  <div ref="host" class="chart"></div>
</template>
