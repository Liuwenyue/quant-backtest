import { createRouter, createWebHistory } from "vue-router";
import WorkbenchView from "./views/WorkbenchView.vue";
import ArchiveView from "./views/ArchiveView.vue";
import TradingView from "./views/TradingView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", name: "workbench", component: WorkbenchView },
    { path: "/archive", name: "archive", component: ArchiveView },
    { path: "/archive/:id", name: "archive-book", component: ArchiveView },
    { path: "/trading", name: "trading", component: TradingView },
  ],
  scrollBehavior() {
    return { top: 0 };
  },
});
