<script setup>
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { FlexRender, getCoreRowModel, getSortedRowModel, useVueTable } from "@tanstack/vue-table";
import { fmtNum, fmtPct, tone } from "../format";

const props = defineProps({
  rows: { type: Array, default: () => [] },
  showOther: { type: Boolean, default: false },
  showMom: { type: Boolean, default: false },
  official: { type: Boolean, default: false },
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

function reasonText(value) {
  return value ? t(`reason.${value}`) : "—";
}
</script>

<template>
  <div class="trade-cards" data-testid="trade-stacked-list">
    <article
      v-for="(row, index) in rows"
      :key="`${row.date}-${row.signalTime}-${index}`"
      class="trade-card"
    >
      <div class="trade-card-head">
        <strong>{{ row.date }} · {{ row.signalTime }}</strong>
        <span class="badge" :class="official ? 'ok' : 'no'">{{ official ? t("official") : t("notOfficial") }}</span>
      </div>
      <dl class="trade-dl">
        <div><dt>{{ t("col.side") }}</dt><dd>{{ t(`side.${row.side}`) }}</dd></div>
        <div><dt>{{ t("col.reason") }}</dt><dd>{{ reasonText(row.reason) }}</dd></div>
        <div><dt>{{ t("col.entry") }}</dt><dd>{{ fmtNum(row.entry, 2) }}</dd></div>
        <div><dt>{{ t("col.exit") }}</dt><dd>{{ fmtNum(row.exit, 2) }}</dd></div>
        <div v-if="showOther"><dt>{{ t("col.other") }}</dt><dd>{{ fmtNum(row.exitOther, 2) }}</dd></div>
        <div v-if="showMom"><dt>{{ t("col.mom") }}</dt><dd>{{ fmtNum(row.mom, 3) }}</dd></div>
        <div v-if="showMom"><dt>{{ t("col.thresh") }}</dt><dd>{{ fmtNum(row.thresh, 3) }}</dd></div>
        <div><dt>{{ t("col.gross") }}</dt><dd :class="tone(row.gross)">{{ fmtPct(row.gross, 3) }}</dd></div>
        <div><dt>{{ t("col.net") }}</dt><dd :class="tone(row.net)">{{ fmtPct(row.net, 3) }}</dd></div>
        <div><dt>{{ t("col.cum") }}</dt><dd :class="tone(row.cum)">{{ fmtPct(row.cum, 3) }}</dd></div>
      </dl>
    </article>
  </div>
  <div class="table-wrap trade-table-desktop">
    <table>
      <thead>
        <tr v-for="headerGroup in table.getHeaderGroups()" :key="headerGroup.id">
          <th
            v-for="header in headerGroup.headers"
            :key="header.id"
            scope="col"
            :aria-sort="header.column.getIsSorted() === 'asc' ? 'ascending' : header.column.getIsSorted() === 'desc' ? 'descending' : 'none'"
            :class="{ left: ['date', 'signalTime', 'side', 'reason'].includes(header.column.id) }"
          >
            <button
              type="button"
              class="sort-control"
              :aria-label="t('table.sortBy', { column: header.column.columnDef.header() })"
              @click="header.column.getToggleSortingHandler()?.($event)"
            >
              <FlexRender :render="header.column.columnDef.header" :props="header.getContext()" />
              <span aria-hidden="true">{{ { asc: " ↑", desc: " ↓" }[header.column.getIsSorted()] || "" }}</span>
            </button>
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
