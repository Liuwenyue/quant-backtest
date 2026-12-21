<script setup>
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import Papa from "papaparse";
import { downloadExport, getJson, postJson } from "../api";
import { fmtPct, fmtWin, tone } from "../format";
import OverviewCards from "../components/OverviewCards.vue";
import EquityChart from "../components/EquityChart.vue";
import PriceChart from "../components/PriceChart.vue";
import TradeTable from "../components/TradeTable.vue";
import CapChart from "../components/CapChart.vue";

const { t } = useI18n();
const status = ref("loading");
const error = ref("");
const workspace = ref(null);
const bars = ref([]);
const blackout = ref("none");
const warmup = ref(true);
const fill = ref("stop");
const costKey = ref(null);
const view = ref("diagnostic");
const book = ref("corrected");
const stop = ref(null);
const target = ref(null);
const hold = ref(null);
const threshold = ref(null);
const capMode = ref("expanding");
const current = ref(null);
const lastRerun = ref(null);
const running = ref(false);
const pins = ref([]);
const day = ref("");
const capDate = ref("");
const capSeries = ref(null);
const capError = ref("");

const reference = computed(() => workspace.value?.diagnostic);
const sample = computed(() => workspace.value?.sample);
const caps = computed(() => workspace.value?.caps);
const officialNone = computed(() => workspace.value?.official?.find((book) => book.id === "official-none"));
const officialHandover = computed(() => workspace.value?.official?.find((book) => book.id === "official-handover"));

function shapeLegacy(book) {
  const official = book.official !== false;
  return {
    official,
    book: "legacy",
    rules: book.rules || null,
    trades: book.trades.map((row) => ({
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
      stopLevel: row.stop_level ?? null,
      targetLevel: row.target_level ?? null,
      exitOther: null,
    })),
    summary: book.summary,
    equity: book.equity,
    vwap: book.chart_vwap || "stored",
    showLevels: !official && book.rules != null,
    call: book.call,
    tradedSessions: book.sessions_with_trades,
    matches: book.replay_matches_file,
    blackout: book.blackout,
    fill: "close_checked",
    cost: book.cost_pct,
    feeChangesWin: false,
    feeGrid: null,
  };
}

function shapeCorrected(book) {
  const block = book.fills[fill.value];
  const summary = block.by_cost[costKey.value];
  const equity = block.equity[costKey.value];
  const useStop = fill.value === "stop";
  return {
    official: false,
    book: "corrected",
    rules: book.rules || null,
    trades: book.trades.map((row, index) => ({
      date: row.date,
      signalTime: row.signal_time,
      side: row.side,
      reason: useStop ? row.reason_stop : row.reason_close,
      entry: row.entry,
      exit: useStop ? row.exit_stop : row.exit_close,
      entryIdx: row.entry_idx,
      exitIdx: useStop ? row.exit_idx : row.close_exit_idx,
      gross: useStop ? row.gross_stop_pct : row.gross_close_pct,
      net: useStop ? row.net_stop_by_cost[costKey.value] : row.net_close_by_cost[costKey.value],
      cum: equity[index].cum,
      mom: null,
      thresh: null,
      stopLevel: row.stop_level,
      targetLevel: row.target_level,
      exitOther: useStop ? row.exit_close : row.exit_stop,
      netDiff: row.net_diff_by_cost[costKey.value],
    })),
    summary,
    equity,
    vwap: book.chart_vwap || (book.rules?.cap_mode === "same_session" ? "same_session" : "causal"),
    showLevels: true,
    call: book.call,
    tradedSessions: book.sessions_with_trades,
    matches: false,
    blackout: book.blackout,
    fill: fill.value,
    cost: summary.cost_pct,
    feeChangesWin: true,
    exitDiffers: book.exit_price_differs,
    regime: book.regime,
    split: book.split,
    feeGrid: useStop ? book.fee_grid_stop : book.fee_grid_close,
  };
}

const activePayload = computed(() => {
  if (view.value === "official-none") return officialNone.value;
  if (view.value === "official-handover") return officialHandover.value;
  if (view.value === "diagnostic") return reference.value;
  return current.value;
});

const shown = computed(() => {
  const payload = activePayload.value;
  if (!payload) return null;
  if (payload.shape === "legacy" || payload.fill === "close_checked") return shapeLegacy(payload);
  return shapeCorrected(payload);
});

const model = computed(() => {
  const viewModel = shown.value;
  const file = sample.value;
  if (!viewModel || !file) return null;
  return {
    official: viewModel.official,
    period: `${file.start} ${file.start_time} – ${file.end} ${file.end_time} ET`,
    barsFile: file.bars_file,
    sessions: file.sessions,
    tradedSessions: viewModel.tradedSessions,
    trades: viewModel.summary.trades,
    wins: viewModel.summary.wins,
    winRate: viewModel.summary.win_rate,
    gross: viewModel.summary.gross_pct,
    net: viewModel.summary.net_pct,
    net2: viewModel.summary.net_pct_2dp,
    fees: viewModel.summary.fees_pct,
    buyHold: file.buy_hold_pct,
    buyHold2: file.buy_hold_2dp,
    firstOpen: file.first_open,
    firstClose: file.first_close,
    lastClose: file.last_close,
    matches: viewModel.matches,
    feeChangesWin: viewModel.feeChangesWin,
    banner: bannerText(viewModel),
  };
});

const locked = computed(() => workspace.value?.constants?.rules || null);

function nearly(left, right) {
  const a = Number(left);
  const b = Number(right);
  return Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) <= 1e-9;
}

function positiveNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) && number > 0;
}

function positiveInt(value) {
  const number = Number(value);
  return Number.isInteger(number) && number >= 1;
}

const defaultCap = computed(() => {
  if (!locked.value) return "expanding";
  return book.value === "legacy" ? locked.value.legacy_cap_mode : locked.value.corrected_cap_mode;
});

const deviations = computed(() => {
  if (!locked.value || stop.value == null) return [];
  const names = [];
  if (!nearly(stop.value, locked.value.stop)) names.push("stop");
  if (!nearly(target.value, locked.value.target)) names.push("target");
  if (Number(hold.value) !== Number(locked.value.hold)) names.push("hold");
  if (!nearly(threshold.value, locked.value.threshold)) names.push("threshold");
  if (capMode.value !== defaultCap.value) names.push("cap_mode");
  return names;
});

const rulesValid = computed(() => (
  positiveNumber(stop.value)
  && positiveNumber(target.value)
  && positiveInt(hold.value)
  && positiveNumber(threshold.value)
  && (capMode.value === "same_session" || capMode.value === "expanding")
));

const canRun = computed(() => rulesValid.value && deviations.value.length <= 1);

function fractionHint(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "";
  return t("rules.fraction", { value: number, pct: (number * 100).toFixed(2) });
}

function applyLocked(nextBook = book.value) {
  const rules = workspace.value?.constants?.rules;
  if (!rules) return;
  book.value = nextBook;
  stop.value = rules.stop;
  target.value = rules.target;
  hold.value = rules.hold;
  threshold.value = rules.threshold;
  capMode.value = nextBook === "legacy" ? rules.legacy_cap_mode : rules.corrected_cap_mode;
}

function selectBook(next) {
  const rules = locked.value;
  const previousDefault = book.value === "legacy" ? rules?.legacy_cap_mode : rules?.corrected_cap_mode;
  const keepCap = capMode.value !== previousDefault;
  book.value = next;
  if (!keepCap && rules) {
    capMode.value = next === "legacy" ? rules.legacy_cap_mode : rules.corrected_cap_mode;
  }
}

function bannerText(viewModel) {
  if (!viewModel || viewModel.official) return "";
  if (viewModel.book === "corrected") return t("rules.bannerCorrected");
  if (viewModel.rules?.cap_mode === "expanding") return t("rules.bannerExpanding");
  if (viewModel.rules && viewModel.rules.locked === false) return t("rules.bannerEducational");
  return t("notOfficial");
}

function capRows(pair, label) {
  if (!pair?.modes) return [];
  return pair.modes.map((row) => ({
    ...row,
    key: `${label}-${pair.blackout}-${row.cap_mode}`,
    label,
  }));
}

const days = computed(() => sample.value?.session_dates || []);
const dirty = computed(() => {
  if (view.value !== "run" || !current.value?.rules) return false;
  const rules = current.value.rules;
  const warmupMoved = book.value === "corrected" && current.value.enforce_warmup !== warmup.value;
  return (
    warmupMoved
    || current.value.blackout !== blackout.value
    || book.value !== rules.book
    || !nearly(stop.value, rules.stop)
    || !nearly(target.value, rules.target)
    || Number(hold.value) !== Number(rules.hold)
    || !nearly(threshold.value, rules.threshold)
    || capMode.value !== rules.cap_mode
  );
});
const lockedLegacyCaps = computed(() => {
  const rows = [];
  for (const item of workspace.value?.official || []) {
    rows.push(...capRows(item.cap_rerun, "legacy"));
  }
  return rows;
});
const lockedCorrectedCaps = computed(() => capRows(reference.value?.cap_rerun, "corrected"));
const runCaps = computed(() => (view.value === "run" ? capRows(current.value?.cap_rerun, "run") : []));

function levelPct(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return (number * 100).toFixed(2);
}

const vwapCaption = computed(() => {
  const key = {
    causal: "chart.vwapCausal",
    stored: "chart.vwapStored",
    same_session: "chart.vwapSameSession",
    expanding_legacy: "chart.vwapExpandingLegacy",
  }[shown.value?.vwap];
  return key ? t(key) : t("chart.vwapMissing");
});
const showMom = computed(() => shown.value?.trades.some((row) => row.mom != null));
const referenceFees = computed(() => reference.value?.fee_grid_stop || []);
const closeReference = computed(() => reference.value?.fills.close.by_cost[reference.value.cost_per_side.toFixed(4)]);
const slotOfficial = computed(() => {
  const target = lastRerun.value?.blackout === "handover" ? officialHandover.value : officialNone.value;
  return target ? shapeLegacy(target) : null;
});
const slotRerun = computed(() => {
  const payload = lastRerun.value;
  if (!payload || payload.official) return null;
  return payload.shape === "legacy" || payload.fill === "close_checked"
    ? shapeLegacy(payload)
    : shapeCorrected(payload);
});

const comparison = computed(() => {
  const rows = [];
  for (const book of workspace.value?.official || []) {
    rows.push({
      book: book.id,
      official: true,
      blackout: book.blackout,
      fill: "close_checked",
      fee: book.cost_pct,
      trades: book.summary.trades,
      win: book.summary.win_rate,
      gross: book.summary.gross_pct,
      net: book.summary.net_pct,
      net2: book.summary.net_pct_2dp,
      fees: book.summary.fees_pct,
      pinned: false,
    });
  }
  for (const row of referenceFees.value) {
    rows.push({
      book: "diagnostic-stop",
      official: false,
      blackout: "none",
      fill: "stop",
      fee: row.cost_pct,
      trades: row.trades,
      win: row.win_rate,
      gross: row.gross_pct,
      net: row.net_pct,
      net2: row.net_pct_2dp,
      fees: row.fees_pct,
      pinned: false,
    });
  }
  if (closeReference.value) {
    rows.push({
      book: "diagnostic-close",
      official: false,
      blackout: "none",
      fill: "close",
      fee: closeReference.value.cost_pct,
      trades: closeReference.value.trades,
      win: closeReference.value.win_rate,
      gross: closeReference.value.gross_pct,
      net: closeReference.value.net_pct,
      net2: closeReference.value.net_pct_2dp,
      fees: closeReference.value.fees_pct,
      pinned: false,
    });
  }
  return rows.concat(pins.value);
});

function blackoutDates(name) {
  return (workspace.value?.constants.blackouts[name] || []).join(", ") || "—";
}

function fillLabel(fill) {
  return fill === "close_checked" ? t("reason.close_checked") : t(`controls.${fill}`);
}

function blackoutLabel(name) {
  if (name === "none") return t("controls.none");
  if (name === "session") return t("controls.session");
  if (name === "handover") return t("controls.handover");
  return name;
}

async function loadCap(date) {
  if (!date) return;
  try {
    capSeries.value = await getJson(`/api/caps?date=${encodeURIComponent(date)}`);
    capError.value = "";
  } catch (err) {
    capError.value = err.message;
  }
}

async function runBacktest() {
  if (!canRun.value) return;
  running.value = true;
  error.value = "";
  try {
    const result = await postJson("/api/run", {
      blackout: blackout.value,
      enforce_warmup: warmup.value,
      book: book.value,
      stop: stop.value,
      target: target.value,
      hold: hold.value,
      threshold: threshold.value,
      cap_mode: capMode.value,
    });
    current.value = result;
    lastRerun.value = result;
    view.value = "run";
  } catch (err) {
    error.value = err.message;
  } finally {
    running.value = false;
  }
}

function pin() {
  const viewModel = shown.value;
  if (!viewModel) return;
  pins.value.push({
    book: view.value,
    official: viewModel.official,
    blackout: viewModel.blackout,
    fill: viewModel.fill,
    fee: viewModel.cost,
    trades: viewModel.summary.trades,
    win: viewModel.summary.win_rate,
    gross: viewModel.summary.gross_pct,
    net: viewModel.summary.net_pct,
    net2: viewModel.summary.net_pct_2dp,
    fees: viewModel.summary.fees_pct,
    pinned: true,
  });
}

function removePin(row) {
  const index = pins.value.indexOf(row);
  if (index >= 0) pins.value.splice(index, 1);
}

function exportComparison() {
  const csv = Papa.unparse(comparison.value.map((row) => ({
    book: row.book,
    official: row.official,
    blackout: row.blackout,
    fill: row.fill,
    fee_pct: row.fee,
    trades: row.trades,
    win_rate: row.win,
    gross_pct: row.gross,
    net_pct: row.net,
    net_pct_2dp: row.net2,
    fees_pct: row.fees,
  })));
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "comparison.csv";
  link.click();
  URL.revokeObjectURL(url);
}

function exportSpec(layout) {
  const payload = activePayload.value;
  const rules = payload?.rules;
  const fields = rules
    ? {
        stop: rules.stop,
        target: rules.target,
        hold: rules.hold,
        threshold: rules.threshold,
        cap_mode: rules.cap_mode,
      }
    : {};
  if (payload?.shape === "legacy" || view.value.startsWith("official")) {
    return {
      kind: payload?.official ? "official" : "legacy",
      blackout: payload?.blackout || "none",
      layout,
      ...fields,
    };
  }
  return {
    kind: "corrected",
    blackout: payload?.blackout || "none",
    enforce_warmup: payload?.enforce_warmup !== false,
    layout,
    ...fields,
  };
}

async function exportEngine() {
  await downloadExport(exportSpec("engine"));
}

async function exportTable() {
  await downloadExport(exportSpec("table"));
}

async function exportReportJson() {
  await downloadExport({ ...exportSpec("engine"), format: "json" });
}

async function exportSummaryCsv() {
  await downloadExport({ ...exportSpec("engine"), format: "summary_csv" });
}

onMounted(async () => {
  try {
    const [body, barBody] = await Promise.all([getJson("/api/workspace"), getJson("/api/bars")]);
    costKey.value = body.diagnostic.cost_per_side.toFixed(4);
    workspace.value = body;
    bars.value = barBody.bars;
    current.value = body.diagnostic;
    applyLocked("corrected");
    capDate.value = body.sample.session_dates[0];
    day.value = body.diagnostic.trades[0]?.date || body.sample.session_dates[0];
    await loadCap(capDate.value);
    status.value = "ready";
  } catch (err) {
    status.value = "error";
    error.value = err.message;
  }
});

watch(capDate, (date) => loadCap(date));
watch(shown, (value) => {
  if (!value?.trades?.length) return;
  const dates = new Set(value.trades.map((row) => row.date));
  if (!dates.has(day.value)) day.value = value.trades[0].date;
});
</script>

<template>
  <main class="page">
    <p v-if="status === 'loading'" class="card">{{ t("loading") }}</p>
    <section v-else-if="status === 'error'" class="card warn">
      <h2>{{ t("errorTitle") }}</h2>
      <p>{{ t("errorBody") }}</p>
      <p class="call">{{ error }}</p>
    </section>
    <template v-else>
      <section class="card official">
        <div class="badge-row">
          <h2>{{ t("official") }}</h2>
          <span class="badge ok">engine.legacy.run_close_stops</span>
        </div>
        <div class="cards">
          <div class="metric">
            <span>{{ t("controls.none") }}</span>
            <strong data-testid="official-none-net" :class="tone(officialNone.summary.net_pct_2dp)">{{ fmtPct(officialNone.summary.net_pct_2dp, 2) }}</strong>
            <em>{{ officialNone.summary.trades }} · {{ fmtWin(officialNone.summary.win_rate, officialNone.summary.wins, officialNone.summary.trades) }}</em>
          </div>
          <div class="metric">
            <span>{{ t("controls.handover") }}</span>
            <strong data-testid="official-handover-net" :class="tone(officialHandover.summary.net_pct_2dp)">{{ fmtPct(officialHandover.summary.net_pct_2dp, 2) }}</strong>
            <em>{{ officialHandover.summary.trades }} · {{ fmtWin(officialHandover.summary.win_rate, officialHandover.summary.wins, officialHandover.summary.trades) }}</em>
          </div>
        </div>
        <div class="choices" style="margin-top: 10px">
          <button type="button" class="ghost" :class="{ on: view === 'official-none' }" @click="view = 'official-none'">{{ t("controls.show") }} · {{ officialNone.summary.trades }}</button>
          <button type="button" class="ghost" :class="{ on: view === 'official-handover' }" @click="view = 'official-handover'">{{ t("controls.show") }} · {{ officialHandover.summary.trades }}</button>
        </div>
        <h3 class="section-gap">{{ t("rules.pairTitle") }}</h3>
        <p class="note">{{ t("rules.pairLocked") }} {{ t("rules.pairNote") }}</p>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th class="left">{{ t("rules.blackout") }}</th>
                <th class="left">{{ t("rules.capMode") }}</th>
                <th>{{ t("overview.trades") }}</th>
                <th>{{ t("overview.net") }}</th>
                <th>{{ t("overview.exact") }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in lockedLegacyCaps" :key="row.key">
                <td class="left">
                  <span class="badge" :class="row.official ? 'ok' : 'no'">{{ row.official ? t("official") : t("notOfficial") }}</span>
                  {{ blackoutLabel(row.blackout) }}
                </td>
                <td class="left">{{ t(`rules.cap.${row.cap_mode}`) }}</td>
                <td>{{ row.trades }}</td>
                <td :class="tone(row.net_pct_2dp)">{{ fmtPct(row.net_pct_2dp, 2) }}</td>
                <td :data-testid="`legacy-cap-${row.blackout}-${row.cap_mode}`" :class="tone(row.net_pct)">{{ fmtPct(row.net_pct, 4) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="card diagnostic">
        <div class="badge-row">
          <h2>{{ t("diag.fees") }}</h2>
          <span class="badge no">{{ t("notOfficial") }}</span>
        </div>
        <p class="note">{{ t("diag.feesLead", { count: reference.trade_count }) }} {{ t("controls.feeNote") }}</p>
        <div class="cards">
          <div v-for="row in referenceFees" :key="row.key" class="metric">
            <span>{{ Number(row.cost_pct).toFixed(2) }}%</span>
            <strong :data-testid="`diagnostic-fee-${Number(row.cost_pct).toFixed(2)}`" :class="tone(row.net_pct_2dp)">{{ fmtPct(row.net_pct_2dp, 2) }}</strong>
            <em>{{ row.trades }} · {{ t("overview.exact") }} {{ fmtPct(row.net_pct, 4) }}</em>
          </div>
        </div>
        <p v-if="closeReference" class="note">
          {{ t("diag.closeAtFee", { fee: closeReference.cost_pct.toFixed(2) }) }}: <strong :class="tone(closeReference.net_pct)">{{ fmtPct(closeReference.net_pct, 4) }}</strong>
          · {{ closeReference.trades }} {{ t("overview.trades") }}
        </p>
        <button type="button" class="ghost" :class="{ on: view === 'diagnostic' }" @click="view = 'diagnostic'">{{ t("controls.show") }}</button>
      </section>

      <section class="card">
        <h2>{{ t("controls.title") }}</h2>
        <h3>{{ t("rules.title") }}</h3>
        <p v-if="locked" class="note">{{ t("rules.lockedNote", { stop: locked.stop, target: locked.target, hold: locked.hold, threshold: locked.threshold }) }}</p>
        <p class="note">{{ t("rules.oneNote") }}</p>
        <p class="note">{{ book === "legacy" ? t("rules.legacyNote") : t("rules.correctedNote") }}</p>
        <p class="note">{{ t("rules.breakerOff") }}</p>
        <div class="rule-grid">
          <label>
            {{ t("rules.stop") }}
            <input v-model.number="stop" type="number" min="0" step="0.001" data-testid="rule-stop" />
            <span class="note">{{ fractionHint(stop) }}</span>
          </label>
          <label>
            {{ t("rules.target") }}
            <input v-model.number="target" type="number" min="0" step="0.001" data-testid="rule-target" />
            <span class="note">{{ fractionHint(target) }}</span>
          </label>
          <label>
            {{ t("rules.hold") }}
            <input v-model.number="hold" type="number" min="1" step="1" data-testid="rule-hold" />
            <span class="note">{{ t("rules.holdHelp") }}</span>
          </label>
          <label>
            {{ t("rules.threshold") }}
            <input v-model.number="threshold" type="number" min="0" step="0.001" data-testid="rule-threshold" />
            <span class="note">{{ fractionHint(threshold) }} {{ t("rules.thresholdHelp") }}</span>
          </label>
        </div>
        <p v-if="locked" class="note">{{ t("rules.capMultiple", { value: locked.cap_multiple }) }}</p>
        <div class="toolbar">
          <div>
            <span class="note">{{ t("rules.book") }}</span>
            <div class="choices">
              <button type="button" class="ghost" :class="{ on: book === 'corrected' }" data-testid="book-corrected" @click="selectBook('corrected')">{{ t("rules.corrected") }}</button>
              <button type="button" class="ghost" :class="{ on: book === 'legacy' }" data-testid="book-legacy" @click="selectBook('legacy')">{{ t("rules.legacy") }}</button>
            </div>
          </div>
          <div>
            <span class="note">{{ t("rules.capMode") }}</span>
            <div class="choices">
              <button type="button" class="ghost" :class="{ on: capMode === 'same_session' }" data-testid="cap-same-session" @click="capMode = 'same_session'">{{ t("rules.cap.same_session") }}</button>
              <button type="button" class="ghost" :class="{ on: capMode === 'expanding' }" data-testid="cap-expanding" @click="capMode = 'expanding'">{{ t("rules.cap.expanding") }}</button>
            </div>
          </div>
          <button type="button" class="ghost" @click="applyLocked('corrected')">{{ t("rules.reset") }}</button>
        </div>
        <p class="note">{{ t("rules.capHelp") }}</p>
        <p class="note">{{ t("rules.warmupNote") }}</p>
        <p v-if="!rulesValid" class="note neg">{{ t("rules.invalid") }}</p>
        <p v-else-if="deviations.length > 1" class="note neg">{{ t("rules.tooMany", { names: deviations.join(", ") }) }}</p>
        <div class="toolbar">
          <label>
            {{ t("controls.blackout") }}
            <select v-model="blackout">
              <option value="none">{{ t("controls.none") }}</option>
              <option value="session">{{ t("controls.session") }}</option>
              <option value="handover">{{ t("controls.handover") }}</option>
            </select>
          </label>
          <div>
            <span class="note">{{ t("controls.warmup") }}</span>
            <div class="choices">
              <button type="button" class="ghost" :class="{ on: warmup }" @click="warmup = true">{{ t("controls.warmupOn") }}</button>
              <button type="button" class="ghost" :class="{ on: !warmup }" @click="warmup = false">{{ t("controls.warmupOff") }}</button>
            </div>
          </div>
          <button type="button" :disabled="running || !canRun" data-testid="run-backtest" @click="runBacktest">{{ running ? t("controls.running") : t("controls.run") }}</button>
          <div>
            <span class="note">{{ t("controls.fill") }}</span>
            <div class="choices">
              <button type="button" class="ghost" :class="{ on: fill === 'stop' }" @click="fill = 'stop'">{{ t("controls.stop") }}</button>
              <button type="button" class="ghost" :class="{ on: fill === 'close' }" @click="fill = 'close'">{{ t("controls.close") }}</button>
            </div>
          </div>
          <div>
            <span class="note">{{ t("controls.fee") }}</span>
            <div class="choices">
              <button
                v-for="row in referenceFees"
                :key="row.key"
                type="button"
                class="ghost"
                :class="{ on: costKey === row.key }"
                @click="costKey = row.key"
              >{{ Number(row.cost_pct).toFixed(2) }}%</button>
            </div>
          </div>
        </div>
        <p class="note">{{ t("controls.dates") }} · {{ t("controls.session") }}: {{ blackoutDates("session") }}</p>
        <p class="note">{{ t("controls.handover") }}: {{ blackoutDates("handover") }}</p>
        <p v-if="dirty" class="note">{{ t("controls.dirty") }}</p>
        <p class="note">{{ t("controls.feeNote") }}</p>
        <p v-if="error" class="note neg">{{ error }}</p>
      </section>

      <section class="card" :class="shown.official ? 'official' : 'diagnostic'">
        <OverviewCards v-if="model" :model="model" />
        <p class="call">{{ t("controls.call") }}: {{ shown.call }}</p>
        <div class="choices">
          <button type="button" class="ghost" @click="exportEngine">{{ t("controls.exportEngine") }}</button>
          <button type="button" class="ghost" @click="exportTable">{{ t("controls.exportTable") }}</button>
          <button type="button" class="ghost" data-testid="export-json" @click="exportReportJson">{{ t("controls.exportReportJson") }}</button>
          <button type="button" class="ghost" data-testid="export-summary" @click="exportSummaryCsv">{{ t("controls.exportSummaryCsv") }}</button>
          <button type="button" class="ghost" @click="pin">{{ t("controls.pin") }}</button>
        </div>
      </section>

      <section v-if="slotOfficial" class="card" data-testid="official-rerun-slots">
        <h2>{{ t("compare.slotsTitle") }}</h2>
        <p class="note">{{ lastRerun && lastRerun.official ? t("compare.slotsSameNote") : t("compare.slotsNote") }}</p>
        <div class="slot-grid">
          <article class="slot-card official">
            <div class="badge-row">
              <h3>{{ t("compare.slotOfficial") }}</h3>
              <span class="badge ok">{{ t("official") }}</span>
            </div>
            <p class="note">{{ blackoutLabel(slotOfficial.blackout) }} · {{ t("rules.legacy") }}</p>
            <p class="slot-metric" :class="tone(slotOfficial.summary.net_pct_2dp)">
              {{ fmtPct(slotOfficial.summary.net_pct_2dp, 2) }}
              <span>({{ fmtPct(slotOfficial.summary.net_pct, 4) }})</span>
            </p>
            <p class="note">{{ slotOfficial.summary.trades }} {{ t("overview.trades") }} · {{ fmtWin(slotOfficial.summary.win_rate, slotOfficial.summary.wins, slotOfficial.summary.trades) }}</p>
          </article>
          <article v-if="slotRerun" class="slot-card diagnostic">
            <div class="badge-row">
              <h3>{{ t("compare.slotRerun") }}</h3>
              <span class="badge no">{{ t("notOfficial") }}</span>
            </div>
            <p class="note">
              {{ blackoutLabel(slotRerun.blackout) }} ·
              {{ slotRerun.book === "legacy" ? t("rules.legacy") : t("rules.corrected") }} ·
              {{ slotRerun.rules ? t(`rules.cap.${slotRerun.rules.cap_mode}`) : "" }}
            </p>
            <p class="slot-metric" :class="tone(slotRerun.summary.net_pct_2dp)">
              {{ fmtPct(slotRerun.summary.net_pct_2dp, 2) }}
              <span>({{ fmtPct(slotRerun.summary.net_pct, 4) }})</span>
            </p>
            <p class="note">{{ slotRerun.summary.trades }} {{ t("overview.trades") }} · {{ fmtWin(slotRerun.summary.win_rate, slotRerun.summary.wins, slotRerun.summary.trades) }}</p>
          </article>
        </div>
      </section>

      <section class="card">
        <h2>{{ t("chart.equity") }}</h2>
        <p class="note">{{ t("chart.equityNote") }} {{ t("chart.maxDd") }} {{ fmtPct(shown.summary.max_drawdown_pct, 3) }}.</p>
        <EquityChart :points="shown.equity" />
      </section>

      <section class="card">
        <div class="badge-row">
          <h2>{{ t("chart.price") }}</h2>
          <label>
            {{ t("chart.day") }}
            <select v-model="day">
              <option v-for="session in days" :key="session" :value="session">{{ session }}</option>
            </select>
          </label>
        </div>
        <p class="note">{{ vwapCaption }}</p>
        <p v-if="shown.showLevels" class="note">{{ t("chart.levelNote", { stop: levelPct(shown.rules?.stop ?? locked?.stop), target: levelPct(shown.rules?.target ?? locked?.target) }) }}</p>
        <PriceChart :bars="bars" :trades="shown.trades" :day="day" :vwap="shown.vwap" :show-levels="shown.showLevels" />
      </section>

      <section class="card">
        <h2>{{ t("col.net") }}</h2>
        <TradeTable :rows="shown.trades" :show-other="shown.book === 'corrected'" :show-mom="showMom" :official="shown.official" />
      </section>

      <section class="card diagnostic">
        <h2>{{ t("diag.title") }}</h2>
        <p class="note">{{ t("diag.intro") }}</p>
        <template v-if="shown.book === 'corrected'">
          <h3>{{ t("diag.fees") }}</h3>
          <p class="note">{{ view === "run" ? t("diag.thisRun") : t("diag.sameRun") }}</p>
          <div class="cards">
            <div v-for="row in shown.feeGrid" :key="row.key" class="metric">
              <span>{{ Number(row.cost_pct).toFixed(2) }}% · {{ fillLabel(shown.fill) }}</span>
              <strong :class="tone(row.net_pct_2dp)">{{ fmtPct(row.net_pct_2dp, 2) }}</strong>
              <em>{{ row.trades }} · {{ fmtWin(row.win_rate, row.wins, row.trades) }}</em>
            </div>
          </div>
          <h3>{{ t("diag.stopClose") }}</h3>
          <p class="note">{{ t("diag.stopCloseNote") }}</p>
          <p class="note">{{ t("diag.differs") }}: {{ activePayload.exit_price_differs }} / {{ activePayload.trade_count }}</p>
        </template>
        <h3>{{ t("rules.pairTitle") }}</h3>
        <p class="note">{{ t("rules.pairLocked") }} {{ t("rules.correctedNote") }}</p>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th class="left">{{ t("rules.capMode") }}</th>
                <th>{{ t("overview.trades") }}</th>
                <th>{{ t("overview.net") }}</th>
                <th>{{ t("overview.exact") }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in lockedCorrectedCaps" :key="row.key">
                <td class="left">
                  <span class="badge no">{{ t("notOfficial") }}</span>
                  {{ t(`rules.cap.${row.cap_mode}`) }}
                </td>
                <td>{{ row.trades }}</td>
                <td :class="tone(row.net_pct_2dp)">{{ fmtPct(row.net_pct_2dp, 2) }}</td>
                <td :data-testid="`corrected-cap-${row.cap_mode}`" :class="tone(row.net_pct)">{{ fmtPct(row.net_pct, 4) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <template v-if="runCaps.length">
          <p class="note">{{ t("rules.pairRun") }} {{ t("rules.pairNote") }}</p>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th class="left">{{ t("rules.capMode") }}</th>
                  <th>{{ t("overview.trades") }}</th>
                  <th>{{ t("overview.net") }}</th>
                  <th>{{ t("overview.exact") }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in runCaps" :key="row.key">
                  <td class="left">
                    <span class="badge" :class="row.official ? 'ok' : 'no'">{{ row.official ? t("official") : t("notOfficial") }}</span>
                    {{ t(`rules.cap.${row.cap_mode}`) }}
                  </td>
                  <td>{{ row.trades }}</td>
                  <td :class="tone(row.net_pct_2dp)">{{ fmtPct(row.net_pct_2dp, 2) }}</td>
                  <td :class="tone(row.net_pct)">{{ fmtPct(row.net_pct, 4) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
        <h3>{{ t("diag.caps") }}</h3>
        <p class="note">{{ t("diag.capsNote") }}</p>
        <h3>{{ t("diag.capVariants") }}</h3>
        <p class="note">{{ t("diag.capVariantsNote") }}</p>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th class="left">{{ t("compare.book") }}</th>
                <th>{{ t("overview.trades") }}</th>
                <th>{{ t("overview.net") }}</th>
                <th>{{ t("overview.exact") }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="book in workspace.cap_variants" :key="book.id">
                <td class="left"><span class="badge no">{{ t("notOfficial") }}</span> {{ t(`diag.cap.${book.id}`) }}</td>
                <td>{{ book.trades }}</td>
                <td :class="tone(book.net_pct_2dp)">{{ fmtPct(book.net_pct_2dp, 2) }}</td>
                <td :class="tone(book.net_pct)">{{ fmtPct(book.net_pct, 3) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="caps" class="cards">
          <div class="metric"><span>{{ t("diag.barsDiffer") }}</span><strong>{{ caps.cleaned_volume_differs }}</strong><em>/ {{ caps.bars }}</em></div>
          <div class="metric"><span>{{ t("diag.storedMatch") }}</span><strong>{{ caps.full_day_matches_stored_volume ? t("diag.yes") : t("diag.mismatches", { count: caps.stored_volume_mismatch_bars }) }}</strong></div>
          <div class="metric"><span>{{ t("diag.rawAbove") }}</span><strong>{{ caps.raw_above_full_day }}</strong></div>
          <div class="metric"><span>{{ t("diag.morning") }}</span><strong>{{ caps.official_morning_signals }} / {{ caps.official_trades }}</strong></div>
          <div class="metric"><span>{{ t("sample.spikes") }}</span><strong>{{ caps.isolated_spikes }}</strong></div>
        </div>
        <label>
          {{ t("chart.day") }}
          <select v-model="capDate">
            <option v-for="session in days" :key="session" :value="session">{{ session }}</option>
          </select>
        </label>
        <p v-if="capError" class="note neg">{{ capError }}</p>
        <CapChart :series="capSeries" />
        <template v-if="activePayload?.regime">
          <h3>{{ t("diag.regime") }}</h3>
          <p class="note">{{ t("diag.regimeNote") }} {{ t("diag.netBasis", { fee: levelPct(activePayload.cost_per_side) }) }}</p>
          <div class="table-wrap">
            <table>
              <thead><tr><th class="left">{{ t("diag.regime") }}</th><th>{{ t("overview.trades") }}</th><th>{{ t("overview.net") }}</th></tr></thead>
              <tbody>
                <tr v-for="row in activePayload.regime" :key="row.regime">
                  <td class="left">{{ t(`diag.regimes.${row.regime}`) }}</td>
                  <td>{{ row.trades }}</td>
                  <td :class="tone(row.net_pct)">{{ fmtPct(row.net_pct, 4) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <h3>{{ t("diag.split") }}</h3>
          <p class="note">{{ t("diag.splitNote") }}</p>
          <p class="note">
            {{ t("diag.train") }} {{ activePayload.split.train_dates[0] }} – {{ activePayload.split.train_dates.at(-1) }}:
            {{ activePayload.split.train_trades }}, {{ fmtPct(activePayload.split.train_net_pct, 4) }}.
            {{ t("diag.test") }} {{ activePayload.split.test_dates[0] }} – {{ activePayload.split.test_dates.at(-1) }}:
            {{ activePayload.split.test_trades }}, {{ fmtPct(activePayload.split.test_net_pct, 4) }}.
          </p>
        </template>
      </section>

      <section class="card">
        <div class="badge-row">
          <h2>{{ t("compare.title") }}</h2>
          <button type="button" class="ghost" @click="exportComparison">{{ t("compare.export") }}</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th class="left">{{ t("compare.book") }}</th>
                <th class="left">{{ t("compare.blackout") }}</th>
                <th class="left">{{ t("compare.fill") }}</th>
                <th>{{ t("compare.fee") }}</th>
                <th>{{ t("overview.trades") }}</th>
                <th>{{ t("overview.win") }}</th>
                <th>{{ t("overview.gross") }}</th>
                <th>{{ t("overview.net") }}</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, index) in comparison" :key="`${row.book}-${row.fill}-${row.fee}-${index}`">
                <td class="left">
                  <span class="badge" :class="row.official ? 'ok' : 'no'">{{ row.official ? t("official") : t("notOfficial") }}</span>
                  {{ row.book }}
                  <span v-if="row.pinned"> · {{ t("compare.pinned") }}</span>
                </td>
                <td class="left">{{ blackoutLabel(row.blackout) }}</td>
                <td class="left">{{ fillLabel(row.fill) }}</td>
                <td>{{ Number(row.fee).toFixed(2) }}%</td>
                <td>{{ row.trades }}</td>
                <td>{{ row.win == null ? "—" : (row.win * 100).toFixed(1) + "%" }}</td>
                <td :class="tone(row.gross)">{{ fmtPct(row.gross, 3) }}</td>
                <td :class="tone(row.net2)">{{ fmtPct(row.net2, 2) }}</td>
                <td>
                  <button v-if="row.pinned" type="button" class="ghost" @click="removePin(row)">{{ t("compare.remove") }}</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <h2>{{ t("gaps.title") }}</h2>
        <p class="note">{{ t("gaps.lead") }}</p>
        <details>
          <summary>{{ t("gaps.title") }}</summary>
          <article v-for="gap in workspace.gaps" :key="gap.id" class="gap">
            <h3>{{ gap.id }}</h3>
            <p lang="zh">{{ gap.zh }}</p>
            <p lang="en">{{ gap.en }}</p>
          </article>
        </details>
      </section>
    </template>
  </main>
</template>
