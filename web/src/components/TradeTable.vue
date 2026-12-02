<script setup>
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { FlexRender, getCoreRowModel, getSortedRowModel, useVueTable } from "@tanstack/vue-table";
import { fmtNum, fmtPct, tone } from "../format";

const props = defineProps({
  rows: { type: Array, default: () => [] },
  showOther: { type: Boolean, default: false },
  showMom: { type: Boolean, default: false },
});

const { t } = useI18n();
const sorting = ref([]);

const columns = computed(() => {
  const cols = [
    { accessorKey: "date", header: () => t("col.date") },
    { accessorKey: "signalTime", header: () => t("col.signal") },
    {
      accessorKey: "side",
      header: () => t("col.side"),
      cell: (info) => t(`side.${info.getValue()}`),
    },
    {
      accessorKey: "reason",
      header: () => t("col.reason"),
      cell: (info) => {
        const value = info.getValue();
        return value ? t(`reason.${value}`) : "—";
      },
    },
    { accessorKey: "entry", header: () => t("col.entry"), cell: (info) => fmtNum(info.getValue(), 2) },
    { accessorKey: "exit", header: () => t("col.exit"), cell: (info) => fmtNum(info.getValue(), 2) },
  ];
  if (props.showOther) {
    cols.push({ accessorKey: "exitOther", header: () => t("col.other"), cell: (info) => fmtNum(info.getValue(), 2) });
  }
  if (props.showMom) {
    cols.push(
      { accessorKey: "mom", header: () => t("col.mom"), cell: (info) => fmtNum(info.getValue(), 3) },
      { accessorKey: "thresh", header: () => t("col.thresh"), cell: (info) => fmtNum(info.getValue(), 3) },
    );
  }
  cols.push(
    { accessorKey: "gross", header: () => t("col.gross"), cell: (info) => fmtPct(info.getValue(), 3) },
    { accessorKey: "net", header: () => t("col.net"), cell: (info) => fmtPct(info.getValue(), 3) },
    { accessorKey: "cum", header: () => t("col.cum"), cell: (info) => fmtPct(info.getValue(), 3) },
  );
  return cols;
});

const table = useVueTable({
  get data() { return props.rows; },
  get columns() { return columns.value; },
  state: { get sorting() { return sorting.value; } },
  onSortingChange: (updater) => {
    sorting.value = typeof updater === "function" ? updater(sorting.value) : updater;
  },
  getCoreRowModel: getCoreRowModel(),
  getSortedRowModel: getSortedRowModel(),
});

function toneOf(cell) {
  const key = cell.column.id;
  if (!["gross", "net", "cum"].includes(key)) return "";
  return tone(cell.getValue());
}
</script>

<template>
  <div class="table-wrap">
    <table>
      <thead>
        <tr v-for="headerGroup in table.getHeaderGroups()" :key="headerGroup.id">
          <th
            v-for="header in headerGroup.headers"
            :key="header.id"
            :class="{ left: ['date', 'signalTime', 'side', 'reason'].includes(header.column.id) }"
            @click="header.column.getToggleSortingHandler()?.($event)"
          >
            <FlexRender :render="header.column.columnDef.header" :props="header.getContext()" />
            {{ { asc: " ↑", desc: " ↓" }[header.column.getIsSorted()] || "" }}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in table.getRowModel().rows" :key="row.id">
          <td
            v-for="cell in row.getVisibleCells()"
            :key="cell.id"
            :class="[toneOf(cell), { left: ['date', 'signalTime', 'side', 'reason'].includes(cell.column.id) }]"
          >
            <FlexRender :render="cell.column.columnDef.cell" :props="cell.getContext()" />
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
