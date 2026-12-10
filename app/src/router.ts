import { createRouter, createWebHashHistory } from "vue-router";
import DatabasesView from "./views/DatabasesView.vue";
import HealthView from "./views/HealthView.vue";
import ImportView from "./views/ImportView.vue";
import NewProjectView from "./views/NewProjectView.vue";
import ProjectView from "./views/ProjectView.vue";
import SettingsView from "./views/SettingsView.vue";
import StartView from "./views/StartView.vue";
import VersionsView from "./views/VersionsView.vue";

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", name: "start", component: StartView },
    { path: "/import", name: "import", component: ImportView },
    { path: "/health", name: "health", component: HealthView },
    { path: "/settings", name: "settings", component: SettingsView },
    { path: "/versions", name: "versions", component: VersionsView },
    { path: "/databases/:name?", name: "databases", component: DatabasesView },
    { path: "/projects/new", name: "new-project", component: NewProjectView },
    { path: "/projects/:id/:tab?", name: "project", component: ProjectView },
  ],
});
