<script setup>
import { useI18n } from "vue-i18n";
import { fmtNum, fmtPct, fmtWin, tone } from "../format";

defineProps({
  model: { type: Object, required: true },
});

const { t } = useI18n();
</script>

<template>
  <div>
    <div class="badge-row">
      <h2>{{ t("overview.title") }}</h2>
      <span class="badge" :class="model.official ? 'ok' : 'no'">
        {{ model.official ? t("official") : t("notOfficial") }}
      </span>
    </div>
    <div class="cards">
      <div class="metric">
        <span>{{ t("sample.period") }}</span>
        <strong style="font-size: 16px">{{ model.period }}</strong>
        <em>{{ model.barsFile }}</em>
      </div>
      <div class="metric">
        <span>{{ t("sample.sessions") }}</span>
        <strong>{{ model.sessions }}</strong>
        <em>{{ t("sample.traded") }} {{ model.tradedSessions }}</em>
      </div>
      <div class="metric">
        <span>{{ t("overview.trades") }}</span>
        <strong>{{ model.trades }}</strong>
      </div>
      <div class="metric">
        <span>{{ t("overview.win") }}</span>
        <strong>{{ fmtWin(model.winRate, model.wins, model.trades) }}</strong>
      </div>
      <div class="metric">
        <span>{{ t("overview.gross") }}</span>
        <strong :class="tone(model.gross)">{{ fmtPct(model.gross, 3) }}</strong>
      </div>
      <div class="metric">
        <span>{{ t("overview.net") }}</span>
        <strong :class="tone(model.net2)">{{ fmtPct(model.net2, 2) }}</strong>
        <em>{{ t("overview.exact") }} {{ fmtPct(model.net, 4) }}</em>
      </div>
      <div class="metric">
        <span>{{ t("overview.fees") }}</span>
        <strong>{{ fmtNum(model.fees, 3) }}</strong>
        <em>{{ t("overview.feesNote") }}</em>
      </div>
      <div class="metric">
        <span>{{ t("sample.buyHold") }}</span>
        <strong :class="tone(model.buyHold2)">{{ fmtPct(model.buyHold2, 2) }}</strong>
        <em>{{ fmtNum(model.firstOpen, 2) }} → {{ fmtNum(model.lastClose, 2) }}</em>
      </div>
    </div>
    <p v-if="model.banner" class="note">{{ model.banner }}</p>
    <p class="note">{{ t("overview.note") }} {{ t("overview.winNote") }} {{ t("sample.buyHoldNote") }}</p>
    <p v-if="model.matches" class="note">{{ t("overview.matches") }}</p>
    <p v-if="model.feeChangesWin" class="note">{{ t("overview.feeWin") }}</p>
  </div>
</template>
