<script setup lang="ts">
import { computed } from "vue";
import { coreStatus } from "../core";
import { useHealth, useProjects } from "../queries";
import { available, blockedBy, installing, installUpdate, updateError } from "../updater";
import StatusDot from "./ui/StatusDot.vue";

const health = useHealth();
const projects = useProjects();
const running = computed(() => (projects.data.value ?? []).filter((p) => p.state === "running"));
const instances = computed(() => {
  const n = running.value.length;
  return {
    text: n === 0 ? "No instances running" : n === 1 ? "1 instance running" : `${n} instances running`,
    title: running.value.map((p) => `${p.name} · localhost:${p.port}`).join("\n"),
  };
});
const postgres = computed(() => health.data.value?.checks.find((c) => c.id === "postgres"));
const core = computed(() => {
  const s = coreStatus.value;
  if (s.state === "ready") return { dot: "ok" as const, text: `Core on :${s.port}` };
  if (s.state === "failed") return { dot: "error" as const, text: "Core failed to start" };
  return { dot: "busy" as const, text: "Starting core…" };
});
</script>

<template>
  <footer class="statusbar">
    <span class="cell"><StatusDot :status="core.dot" />{{ core.text }}</span>
    <span v-if="postgres" class="cell"><StatusDot :status="postgres.status" />{{ postgres.label }} · {{ postgres.detail }}</span>
    <span class="cell" :title="instances.title">
      <StatusDot :status="running.length ? 'ok' : 'idle'" />{{ instances.text }}
    </span>
    <span class="grow" />
    <span v-if="updateError" class="update-err" :title="updateError">Update failed: {{ updateError }}</span>
    <button
      v-if="available"
      type="button"
      class="update"
      :disabled="installing"
      :title="blockedBy ? `Installs once ${blockedBy} has finished` : `Install OdooDeck ${available.version}`"
      @click="installUpdate"
    >
      {{ installing ? "Downloading update…" : `Update to ${available.version}` }}
    </button>
    <span>OdooDeck {{ health.data.value?.version ?? "" }}</span>
  </footer>
</template>

<style scoped>
.update {
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--accent-border);
  border-radius: 10px;
  background: var(--accent-subtle);
  color: var(--accent-text);
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.update:disabled {
  cursor: default;
  opacity: 0.7;
}
.update-err {
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--err-text);
}
.statusbar {
  display: flex;
  align-items: center;
  gap: 18px;
  height: 28px;
  flex: none;
  padding: 0 14px;
  background: var(--bg-chrome);
  border-top: 1px solid var(--border);
  font-size: 12px;
  color: var(--text-3);
}
.cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.grow {
  flex: 1;
}
</style>
