<script setup>
import { ref } from "vue";
import { useI18n } from "vue-i18n";

const { t } = useI18n();
const desk = ref("paper");
const step = ref("form");
const checked = ref(false);
const symbol = ref("NVDA");
const quantity = ref(1);
const orderType = ref("market");

function review() {
  checked.value = false;
  step.value = "review";
}

function confirm() {
  if (!checked.value) return;
  step.value = "done";
}

function reset() {
  checked.value = false;
  step.value = "form";
}
</script>

<template>
  <main class="page">
    <section class="card warn">
      <h2>{{ t("trading.title") }}</h2>
      <p>{{ t("trading.lead") }}</p>
      <div class="choices">
        <button type="button" class="ghost" :class="{ on: desk === 'paper' }" @click="desk = 'paper'">{{ t("trading.paper") }}</button>
        <button type="button" class="ghost" :class="{ on: desk === 'live' }" @click="desk = 'live'">{{ t("trading.live") }}</button>
      </div>
    </section>
    <div class="shell-grid">
      <section class="card">
        <h3>{{ t("trading.signals") }}</h3>
        <p class="note">{{ t("trading.signalsBody") }}</p>
        <button type="button" disabled>{{ t("trading.disabled") }}</button>
      </section>
      <section class="card">
        <h3>{{ t("trading.positions") }}</h3>
        <p class="note">{{ t("trading.positionsBody") }}</p>
      </section>
      <section class="card">
        <h3>{{ t("trading.cancel") }}</h3>
        <p class="note">{{ t("trading.cancelBody") }}</p>
        <button type="button" disabled>{{ t("trading.disabled") }}</button>
      </section>
    </div>
    <section class="card">
      <h3>{{ t("trading.order") }} · {{ desk === "live" ? t("trading.live") : t("trading.paper") }}</h3>
      <form v-if="step === 'form'" class="toolbar" @submit.prevent="review">
        <label>{{ t("trading.symbol") }} <input v-model="symbol" type="text" /></label>
        <label>{{ t("trading.qty") }} <input v-model.number="quantity" type="number" min="1" /></label>
        <label>
          {{ t("trading.type") }}
          <select v-model="orderType">
            <option value="market">market</option>
            <option value="limit">limit</option>
          </select>
        </label>
        <button type="submit">{{ t("trading.review") }}</button>
      </form>
      <div v-else-if="step === 'review'">
        <p>{{ symbol }} · {{ quantity }} · {{ orderType }} · {{ desk }}</p>
        <label class="check">
          <input v-model="checked" type="checkbox" />
          {{ t("trading.check") }}
        </label>
        <div class="choices" style="margin-top: 10px">
          <button type="button" :disabled="!checked" @click="confirm">{{ t("trading.confirm") }}</button>
          <button type="button" class="ghost" @click="reset">{{ t("trading.reset") }}</button>
        </div>
      </div>
      <div v-else>
        <p data-testid="order-not-sent">{{ t("trading.notSent") }}</p>
        <button type="button" class="ghost" @click="reset">{{ t("trading.reset") }}</button>
      </div>
    </section>
  </main>
</template>
