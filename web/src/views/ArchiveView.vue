<script setup>
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useI18n } from "vue-i18n";
import { downloadExport, getJson } from "../api";
import { fmtPct, fmtWin, tone } from "../format";
import EquityChart from "../components/EquityChart.vue";
import PriceChart from "../components/PriceChart.vue";
import TradeTable from "../components/TradeTable.vue";

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const books = ref([]);
const detail = ref(null);
const error = ref("");
const day = ref("");

const id = computed(() => route.params.id);

async function loadIndex() {
  const body = await getJson("/api/archive");
  books.value = body.books;
}

async function loadDetail(bookId) {
  error.value = "";
  detail.value = null;
  try {
    detail.value = await getJson(`/api/archive/${bookId}`);
    day.value = detail.value.trades[0]?.date || detail.value.sample?.session_dates?.[0] || "";
  } catch (err) {
    error.value = err.message;
  }
}

watch(id, async (bookId) => {
  try {
    if (!books.value.length) await loadIndex();
    if (bookId) await loadDetail(bookId);
    else detail.value = null;
  } catch (err) {
    error.value = err.message;
  }
}, { immediate: true });

const rows = computed(() => (detail.value?.trades || []).map((row) => ({
  date: row.date,
  signalTime: row.signal_time,
  side: row.side,
  reason: row.reason,
  entry: row.entry,
  exit: row.exit,
  entryIdx: row.entry_idx,
  exitIdx: row.exit_idx,
  gross: row.gross_pct,
  net: row.net_pct,
  cum: row.cum,
  mom: row.mom15_pct,
  thresh: row.thresh_pct,
  stopLevel: null,
  targetLevel: null,
})));

const days = computed(() => detail.value?.sample?.session_dates || []);
const showMom = computed(() => rows.value.some((row) => row.mom != null));
</script>

<template>
  <main class="page">
    <section v-if="error" class="card warn"><p>{{ error }}</p></section>
    <section v-if="!id" class="card">
      <h2>{{ t("archive.title") }}</h2>
      <p class="note">{{ t("archive.lead") }}</p>
      <p class="note">{{ t("archive.omitted") }}</p>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th class="left">{{ t("compare.book") }}</th>
              <th>{{ t("overview.trades") }}</th>
              <th>{{ t("overview.win") }}</th>
              <th>{{ t("overview.net") }}</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="book in books" :key="book.id">
              <td class="left">
                {{ book.symbol }} · {{ book.file }}
                <span v-if="book.unreproducible" class="badge bad">{{ t("unreproducible") }}</span>
              </td>
              <td>{{ book.trades }}</td>
              <td>{{ fmtWin(book.win_rate, book.wins, book.trades) }}</td>
              <td :class="tone(book.net_pct_2dp)">{{ fmtPct(book.net_pct_2dp, 2) }}</td>
              <td><button type="button" class="ghost" @click="router.push(`/archive/${book.id}`)">{{ t("archive.open") }}</button></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <template v-else-if="detail">
      <section class="card" :class="detail.unreproducible ? 'warn' : ''">
        <div class="badge-row">
          <h2>{{ detail.symbol }} · {{ detail.file }}</h2>
          <button type="button" class="ghost" @click="router.push('/archive')">{{ t("archive.back") }}</button>
        </div>
        <p v-if="detail.unreproducible" class="note" data-testid="aaoi-v2-warning">
          <strong>{{ t("archive.aaoiTitle") }}</strong>
          {{ t("archive.aaoiBody") }}
          {{ t("archive.entryMisses") }}: {{ detail.kline_entry_misses }} / {{ detail.trade_count }}.
          <span v-if="detail.engine_replay_net_pct != null">
            {{ t("archive.replay") }}: {{ fmtPct(detail.engine_replay_net_pct, 3) }}
            ({{ detail.engine_replay_trades }}).
          </span>
        </p>
        <div class="cards">
          <div class="metric"><span>{{ t("overview.trades") }}</span><strong>{{ detail.trade_count }}</strong></div>
          <div class="metric"><span>{{ t("overview.win") }}</span><strong>{{ fmtWin(detail.win_rate, detail.wins, detail.trade_count) }}</strong></div>
          <div class="metric"><span>{{ t("overview.gross") }}</span><strong :class="tone(detail.gross_pct)">{{ fmtPct(detail.gross_pct, 3) }}</strong></div>
          <div class="metric">
            <span>{{ t("overview.net") }}</span>
            <strong :class="tone(detail.net_pct_2dp)">{{ fmtPct(detail.net_pct_2dp, 2) }}</strong>
            <em>{{ fmtPct(detail.net_pct, 4) }}</em>
          </div>
          <div class="metric"><span>{{ t("overview.fees") }}</span><strong>{{ detail.fees_pct }}</strong></div>
          <div v-if="detail.sample" class="metric">
            <span>{{ t("sample.buyHold") }}</span>
            <strong :class="tone(detail.sample.buy_hold_2dp)">{{ fmtPct(detail.sample.buy_hold_2dp, 2) }}</strong>
            <em>{{ detail.sample.bars_file }}</em>
          </div>
        </div>
        <p class="note">{{ t("overview.note") }} {{ detail.start }} – {{ detail.end }}.</p>
        <button type="button" class="ghost" @click="downloadExport({ kind: 'archive', id: detail.id })">{{ t("controls.exportEngine") }}</button>
      </section>
      <section class="card">
        <h2>{{ t("chart.equity") }}</h2>
        <p class="note">{{ t("chart.equityNote") }} {{ t("chart.maxDd") }} {{ fmtPct(detail.max_drawdown_pct, 3) }}.</p>
        <EquityChart :points="detail.equity" />
      </section>
      <section v-if="detail.bars" class="card">
        <div class="badge-row">
          <h2>{{ t("chart.price") }}</h2>
          <label>
            {{ t("chart.day") }}
            <select v-model="day">
              <option v-for="session in days" :key="session" :value="session">{{ session }}</option>
            </select>
          </label>
        </div>
        <p class="note">{{ t("chart.vwapMissing") }} {{ t("archive.noLevels") }} {{ t("chart.ambiguous") }}</p>
        <p class="note">{{ t("chart.exitsDrawn") }} {{ detail.exits_drawn }} · {{ t("chart.exitsAmbiguous") }} {{ detail.exits_ambiguous }}</p>
        <PriceChart :bars="detail.bars" :trades="rows" :day="day" vwap="none" :show-levels="false" />
      </section>
      <section class="card">
        <TradeTable :rows="rows" :show-mom="showMom" />
      </section>
    </template>
  </main>
</template>
