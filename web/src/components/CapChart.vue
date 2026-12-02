<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import * as echarts from "echarts";

const props = defineProps({
  series: { type: Object, default: null },
});

const { locale } = useI18n();
const host = ref(null);
let chart;

function draw() {
  if (!chart || !props.series) return;
  chart.setOption({
    animation: false,
    tooltip: { trigger: "axis" },
    legend: { top: 0 },
    grid: { left: 72, right: 18, top: 36, bottom: 28 },
    xAxis: { type: "category", data: props.series.time, axisLabel: { hideOverlap: true } },
    yAxis: { type: "value", axisLabel: { formatter: (value) => `${Math.round(value / 1000)}k` } },
    series: [
      { name: "vol_raw", type: "line", showSymbol: false, data: props.series.raw, lineStyle: { width: 1, color: "#8d8a82" } },
      { name: "vol_lookahead", type: "line", showSymbol: false, data: props.series.full_day, lineStyle: { width: 1.6, color: "#1d4f73" } },
      { name: "vol_causal", type: "line", showSymbol: false, data: props.series.causal, lineStyle: { width: 1.6, color: "#8a5a12" } },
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
watch(() => [props.series, locale.value], draw);
</script>

<template>
  <div ref="host" class="chart short"></div>
</template>
