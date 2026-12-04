import { VueQueryPlugin } from "@tanstack/vue-query";
import { createPinia } from "pinia";
import { createApp } from "vue";
import App from "./App.vue";
import { connectCore } from "./core";
import { connectEvents } from "./events";
import { router } from "./router";
import "./styles/tokens.css";

createApp(App).use(createPinia()).use(router).use(VueQueryPlugin).mount("#app");
void connectCore();
connectEvents();
