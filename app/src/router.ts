import { createRouter, createWebHashHistory } from "vue-router";
import HealthView from "./views/HealthView.vue";

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", redirect: "/health" },
    { path: "/health", name: "health", component: HealthView },
  ],
});
