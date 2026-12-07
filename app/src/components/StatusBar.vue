<script setup lang="ts">
import { computed } from "vue";
import { coreStatus } from "../core";
import { useHealth, useProjects } from "../queries";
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
    <span>OdooDeck {{ health.data.value?.version ?? "" }}</span>
  </footer>
</template>

<style scoped>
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
