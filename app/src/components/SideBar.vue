<script setup lang="ts">
import { Activity, Database, Layers, Plus, Settings2 } from "lucide-vue-next";
import { computed } from "vue";
import { useHealth } from "../queries";

const health = useHealth();
const healthIssues = computed(() => health.data.value?.checks.filter((c) => c.status !== "ok").length ?? 0);
</script>

<template>
  <aside class="sidebar">
    <nav aria-label="Sections" class="nav">
      <span class="item disabled" title="Arrives in M4"><Layers :size="16" /><span class="grow">Odoo versions</span></span>
      <span class="item disabled" title="Arrives in M3"><Database :size="16" /><span class="grow">Databases</span></span>
      <RouterLink to="/health" class="item" active-class="active">
        <Activity :size="16" /><span class="grow">Health</span>
        <span v-if="healthIssues" class="badge">{{ healthIssues }}</span>
      </RouterLink>
    </nav>

    <section aria-label="Projects" class="projects">
      <div class="section-head">
        <span>Projects</span>
        <button type="button" class="add" aria-label="New project" disabled><Plus :size="15" /></button>
      </div>
      <p class="empty">No projects yet. Importing a workspace arrives in M1.</p>
    </section>

    <span class="item disabled"><Settings2 :size="16" /><span class="grow">Settings</span></span>
  </aside>
</template>

<style scoped>
.sidebar {
  display: flex;
  flex-direction: column;
  gap: 18px;
  width: 248px;
  flex: none;
  padding: 12px 10px;
  background: var(--bg-chrome);
  border-right: 1px solid var(--border);
}
.nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.item {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 32px;
  padding: 0 10px;
  border-radius: 7px;
  color: var(--text-2);
  font-weight: 500;
  text-decoration: none;
}
.item:hover:not(.disabled) {
  background: var(--bg-hover);
}
.item.active {
  background: var(--bg);
  color: var(--text);
  font-weight: 600;
  box-shadow: var(--shadow-raised);
}
.item.disabled {
  opacity: 0.5;
}
.grow {
  flex: 1;
}
.badge {
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: var(--warn-bg);
  color: var(--warn-text);
  font-size: 11px;
  font-weight: 600;
  text-align: center;
  line-height: 18px;
}
.projects {
  flex: 1;
  min-height: 0;
}
.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 4px 4px 10px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.5px;
  text-transform: uppercase;
  color: var(--text-muted);
}
.add {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-3);
}
.empty {
  margin: 6px 10px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted);
}
</style>
