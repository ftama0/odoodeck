import { QueryClient, VueQueryPlugin } from "@tanstack/vue-query";
import { createPinia } from "pinia";
import { createApp } from "vue";
import App from "./App.vue";
import { connectCore } from "./core";
import { connectEvents } from "./events";
import { connectLive } from "./live";
import { connectNotifications } from "./notify";
import { router } from "./router";
import { connectTray } from "./tray";
import "./styles/tokens.css";

const queryClient = new QueryClient();
createApp(App).use(createPinia()).use(router).use(VueQueryPlugin, { queryClient }).mount("#app");
void connectCore();
connectEvents();
connectLive(queryClient);
connectNotifications(queryClient);
connectTray(queryClient);
