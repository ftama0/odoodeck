<script setup lang="ts">
import CommandPalette from "./components/CommandPalette.vue";
import SideBar from "./components/SideBar.vue";
import StateNotice from "./components/StateNotice.vue";
import StatusBar from "./components/StatusBar.vue";
import TitleBar from "./components/TitleBar.vue";
import StatusDot from "./components/ui/StatusDot.vue";
import { onMounted } from "vue";
import { coreStatus } from "./core";
import { watchForUpdates } from "./updater";

onMounted(watchForUpdates);
</script>

<template>
  <div class="window">
    <TitleBar />
    <div class="body">
      <SideBar />
      <main class="main">
        <div v-if="coreStatus.state === 'starting'" class="notice">
          <StatusDot status="busy" /> Starting the OdooDeck core…
        </div>
        <div v-else-if="coreStatus.state === 'failed'" class="notice notice--error">
          <strong>The OdooDeck core could not start.</strong>
          <span>{{ coreStatus.message }}</span>
        </div>
        <template v-else>
          <StateNotice v-if="coreStatus.state === 'ready'" />
          <RouterView />
        </template>
      </main>
    </div>
    <StatusBar />
    <CommandPalette v-if="coreStatus.state === 'ready'" />
  </div>
</template>

<style scoped>
.window {
  display: flex;
  flex-direction: column;
  height: 100vh;
  overflow: hidden;
}
.body {
  display: flex;
  flex: 1;
  min-height: 0;
}
.main {
  flex: 1;
  min-width: 0;
  overflow: auto;
}
.notice {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 28px;
  color: var(--text-3);
}
.notice--error {
  flex-direction: column;
  align-items: flex-start;
  padding: 16px;
  border: 1px solid var(--err-border);
  border-radius: var(--radius-lg);
  background: var(--err-bg);
  color: var(--err-text);
  user-select: text;
}
</style>
