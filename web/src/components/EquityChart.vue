<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import * as echarts from "echarts";

const props = defineProps({
  points: { type: Array, default: () => [] },
});

const { t, locale } = useI18n();
const host = ref(null);
let chart;

function draw() {
  if (!chart) return;
  const labels = props.points.map((point) => `${point.date} ${point.time}`);
  chart.setOption({
    animation: false,
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: [
      { left: 58, right: 16, top: 36, height: 250 },
      { left: 58, right: 16, top: 330, height: 90 },
    ],
    xAxis: [
      { type: "category", data: labels, gridIndex: 0, axisLabel: { show: false } },
      { type: "category", data: labels, gridIndex: 1, axisLabel: { show: false } },
    ],
    yAxis: [
      {
        type: "value",
        gridIndex: 0,
        scale: true,
        splitNumber: 4,
        axisLabel: { formatter: (value) => `${Number(value).toFixed(1)}%` },
      },
      {
        type: "value",
        gridIndex: 1,
        scale: true,
        splitNumber: 3,
        axisLabel: { formatter: (value) => `${Number(value).toFixed(1)}%`, hideOverlap: true },
      },
    ],
    series: [
      {
        name: t("chart.cum"),
        type: "line",
        color: "#1d4f73",
        xAxisIndex: 0,
        yAxisIndex: 0,
        showSymbol: false,
        data: props.points.map((point) => point.cum),
        lineStyle: { color: "#1d4f73", width: 2 },
        itemStyle: { color: "#1d4f73" },
        areaStyle: { color: "rgba(29, 79, 115, 0.08)" },
      },
      {
        name: t("chart.dd"),
        type: "line",
        color: "#8d2f2f",
        xAxisIndex: 1,
        yAxisIndex: 1,
        showSymbol: false,
        data: props.points.map((point) => point.dd),
        lineStyle: { color: "#8d2f2f", width: 1.5 },
        itemStyle: { color: "#8d2f2f" },
        areaStyle: { color: "rgba(141, 47, 47, 0.16)" },
      },
    ],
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

watch(() => [props.points, locale.value], draw);
</script>

<template>
  <div ref="host" class="chart"></div>
</template>
