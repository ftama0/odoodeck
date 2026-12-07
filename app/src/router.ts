import { createRouter, createWebHashHistory } from "vue-router";
import HealthView from "./views/HealthView.vue";
import ImportView from "./views/ImportView.vue";
import ProjectView from "./views/ProjectView.vue";
import StartView from "./views/StartView.vue";

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", name: "start", component: StartView },
    { path: "/import", name: "import", component: ImportView },
    { path: "/health", name: "health", component: HealthView },
    { path: "/projects/:id/:tab?", name: "project", component: ProjectView },
  ],
});
