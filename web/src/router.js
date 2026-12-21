import { createRouter, createWebHistory } from "vue-router";
import WorkbenchView from "./views/WorkbenchView.vue";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", name: "workbench", component: WorkbenchView },
    { path: "/archive", name: "archive", component: () => import("./views/ArchiveView.vue") },
    { path: "/archive/:id", name: "archive-book", component: () => import("./views/ArchiveView.vue") },
    { path: "/trading", name: "trading", component: () => import("./views/TradingView.vue") },
  ],
  scrollBehavior() {
    return { top: 0 };
  },
});
