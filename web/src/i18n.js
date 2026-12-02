import { createI18n } from "vue-i18n";
import en from "./locales/en";
import zh from "./locales/zh";

const saved = localStorage.getItem("workbench-locale");

export const i18n = createI18n({
  legacy: false,
  locale: saved === "en" || saved === "zh" ? saved : "zh",
  fallbackLocale: "en",
  messages: { en, zh },
});
