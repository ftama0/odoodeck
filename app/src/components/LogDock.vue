<script setup lang="ts">
import { ChevronDown, ChevronUp, Search } from "lucide-vue-next";
import { computed, onMounted, watch } from "vue";
import { type LevelFilter, useLogs } from "../stores/logs";
import LogList from "./LogList.vue";

const props = defineProps<{ projectId: number; running: boolean; fill?: boolean }>();
const logs = useLogs();

const LEVELS: { id: LevelFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "warning", label: "Warnings" },
  { id: "error", label: "Errors" },
];

const open = computed(() => props.fill || logs.dockOpen);
const entries = computed(() => logs.filtered(props.projectId));
const errors = computed(() => logs.errorCount(props.projectId));
const empty = computed(() => {
  if (logs.entries(props.projectId).length) return "No entries match the filter.";
  return props.running ? "Waiting for Odoo to write to its log…" : "Start the project to see its log here.";
});

onMounted(() => void logs.load(props.projectId));
watch(
  () => props.projectId,
  (id) => void logs.load(id),
);
</script>

<template>
  <section class="dock" :class="{ fill, closed: !open }" aria-label="Log panel">
    <header class="bar">
      <span class="title">Logs</span>
      <span class="grow" />
      <template v-if="open">
        <div role="group" aria-label="Log level" class="levels">
          <button
            v-for="l in LEVELS"
            :key="l.id"
            type="button"
            :class="{ on: logs.level === l.id }"
            :aria-pressed="logs.level === l.id"
            @click="logs.level = l.id"
          >
            {{ l.label }}<span v-if="l.id === 'error' && errors" class="count">{{ errors }}</span>
          </button>
        </div>
        <label class="search">
          <Search :size="13" aria-hidden="true" />
          <input v-model="logs.query" type="search" placeholder="Filter" aria-label="Filter log entries" />
        </label>
      </template>
      <button
        v-if="!fill"
        type="button"
        class="icon"
        :aria-label="open ? 'Hide log panel (Ctrl J)' : 'Show log panel (Ctrl J)'"
        :title="open ? 'Hide (Ctrl J)' : 'Show (Ctrl J)'"
        @click="logs.dockOpen = !logs.dockOpen"
      >
        <ChevronDown v-if="open" :size="14" /><ChevronUp v-else :size="14" />
      </button>
    </header>
    <LogList v-if="open" :entries="entries" :empty="empty" />
  </section>
</template>

<style scoped>
.dock {
  display: flex;
  flex-direction: column;
  height: 220px;
  flex: none;
  border-top: 1px solid var(--border);
  background: var(--bg-subtle);
}
.dock.fill {
  flex: 1;
  height: auto;
  min-height: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.dock.closed {
  height: auto;
}
.bar {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 36px;
  flex: none;
  padding: 0 10px 0 16px;
  border-bottom: 1px solid var(--divider);
}
.closed .bar {
  border-bottom: 0;
}
.title {
  font-size: 12px;
  font-weight: 600;
}
.grow {
  flex: 1;
}
.levels {
  display: inline-flex;
  padding: 2px;
  border-radius: 7px;
  background: var(--divider);
}
.levels button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 8px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  font-size: 11.5px;
  color: var(--text-3);
  cursor: pointer;
}
.levels button.on {
  background: var(--bg-raised);
  color: var(--text);
  box-shadow: 0 1px 2px rgba(24, 24, 27, 0.08);
}
.count {
  height: 16px;
  padding: 0 5px;
  border-radius: 8px;
  background: var(--err-bg);
  color: var(--err-text);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 16px;
}
.search {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  background: var(--bg);
  color: var(--text-muted);
}
.search input {
  width: 140px;
  border: 0;
  outline: 0;
  background: transparent;
  font: inherit;
  font-size: 12px;
  color: var(--text);
}
.icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
}
.icon:hover {
  background: var(--bg-hover);
}
</style>
