import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

const api = "http://127.0.0.1:8787";

export default defineConfig({
  plugins: [vue()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/zrender")) {
            return "zrender";
          }
          if (id.includes("node_modules/echarts")) {
            return "echarts";
          }
          if (id.includes("node_modules/vue") || id.includes("node_modules/@vue") || id.includes("node_modules/@tanstack")) {
            return "vendor";
          }
          return undefined;
        },
      },
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: { "/api": api },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
    proxy: { "/api": api },
  },
});
