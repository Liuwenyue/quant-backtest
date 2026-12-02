<script setup>
import { onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import DisclaimerBar from "./components/DisclaimerBar.vue";
import { getJson } from "./api";

const { t, locale } = useI18n();
const engineUp = ref(true);

function setLocale(next) {
  locale.value = next;
  localStorage.setItem("workbench-locale", next);
  document.documentElement.lang = next;
}

onMounted(async () => {
  document.documentElement.lang = locale.value;
  try {
    await getJson("/api/health");
    engineUp.value = true;
  } catch {
    engineUp.value = false;
  }
});

watch(locale, (value) => {
  document.title = t("app.title");
  document.documentElement.lang = value;
}, { immediate: true });
</script>

<template>
  <div class="app">
    <header class="top">
      <div class="top-row">
        <div>
          <p class="eyebrow">NVDA / AAOI</p>
          <h1>{{ t("app.title") }}</h1>
          <p class="sub">{{ t("app.subtitle") }}</p>
        </div>
        <div class="lang" role="group" aria-label="language">
          <button type="button" :class="{ on: locale === 'zh' }" @click="setLocale('zh')">中文</button>
          <button type="button" :class="{ on: locale === 'en' }" @click="setLocale('en')">English</button>
        </div>
      </div>
      <nav class="nav">
        <RouterLink to="/">{{ t("nav.workbench") }}</RouterLink>
        <RouterLink to="/archive">{{ t("nav.archive") }}</RouterLink>
        <RouterLink to="/trading">{{ t("nav.trading") }}</RouterLink>
        <span v-if="!engineUp" class="badge bad">{{ t("offline") }}</span>
      </nav>
    </header>
    <RouterView />
    <DisclaimerBar />
  </div>
</template>
