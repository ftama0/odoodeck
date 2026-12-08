<script setup lang="ts">
import { Activity, Database, Layers, Plus, Settings2 } from "lucide-vue-next";
import { computed } from "vue";
import { useRoute } from "vue-router";
import type { ProjectOut } from "../live";
import { useHealth, useProjects } from "../queries";
import StatusDot from "./ui/StatusDot.vue";

const health = useHealth();
const healthIssues = computed(() => health.data.value?.checks.filter((c) => c.status !== "ok").length ?? 0);

const route = useRoute();
const projects = useProjects();

function dot(p: ProjectOut): "ok" | "warning" | "error" | "idle" | "busy" {
  if (p.error || p.state === "failed") return "error";
  if (p.state === "running") return "ok";
  if (p.state === "starting" || p.state === "stopping") return "busy";
  return p.needs_setup ? "warning" : "idle";
}
// Grouped by version and edition, newest version first (mockup: Sidebar).
const groups = computed(() => {
  const byKey = new Map<string, NonNullable<typeof projects.data.value>>();
  for (const p of projects.data.value ?? []) {
    const key = `${p.odoo_version} · ${p.edition === "enterprise" ? "Enterprise" : "Community"}`;
    byKey.set(key, [...(byKey.get(key) ?? []), p]);
  }
  return [...byKey.entries()]
    .sort(([a], [b]) => b.localeCompare(a, undefined, { numeric: true }))
    .map(([label, items]) => ({ label, items: [...items].sort((a, b) => a.name.localeCompare(b.name)) }));
});
</script>

<template>
  <aside class="sidebar">
    <nav aria-label="Sections" class="nav">
      <RouterLink to="/versions" class="item" active-class="active">
        <Layers :size="16" /><span class="grow">Odoo versions</span>
      </RouterLink>
      <RouterLink to="/databases" class="item" :class="{ active: route.path.startsWith('/databases') }">
        <Database :size="16" /><span class="grow">Databases</span>
      </RouterLink>
      <RouterLink to="/health" class="item" active-class="active">
        <Activity :size="16" /><span class="grow">Health</span>
        <span v-if="healthIssues" class="badge">{{ healthIssues }}</span>
      </RouterLink>
    </nav>

    <section aria-label="Projects" class="projects">
      <div class="section-head">
        <span>Projects</span>
        <RouterLink to="/import" class="add" aria-label="Import a workspace" title="Import a workspace">
          <Plus :size="15" />
        </RouterLink>
      </div>
      <p v-if="projects.isError.value" class="empty">{{ projects.error.value?.message }}</p>
      <p v-else-if="projects.data.value && !projects.data.value.length" class="empty">
        No projects yet. <RouterLink to="/import">Import a workspace</RouterLink> to bring yours in.
      </p>
      <div v-else class="list">
        <template v-for="group in groups" :key="group.label">
          <div class="group">{{ group.label }}</div>
          <RouterLink
            v-for="p in group.items"
            :key="p.id"
            :to="`/projects/${p.id}`"
            class="item project"
            :class="{ active: route.params.id === String(p.id) }"
            :title="p.error ?? p.state_error ?? p.toml_path"
          >
            <StatusDot :status="dot(p)" />
            <span class="grow name">{{ p.name }}</span>
            <span v-if="p.error" class="flag flag--err">missing</span>
            <span v-else-if="p.state === 'failed'" class="flag flag--err">failed</span>
            <span v-else-if="p.state === 'running' && p.port" class="port mono">:{{ p.port }}</span>
            <span v-else-if="p.needs_setup" class="flag">setup</span>
          </RouterLink>
        </template>
      </div>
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
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
}
.list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  overflow: auto;
}
.group {
  padding: 8px 10px 4px;
  font-size: 11.5px;
  color: var(--text-muted);
}
.project {
  font-weight: 500;
}
.name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.port {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-muted);
}
.flag {
  font-size: 11px;
  font-weight: 500;
  color: var(--warn-text);
}
.flag--err {
  color: var(--err-text);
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
.add:hover {
  background: var(--bg-hover);
}
.empty a {
  color: var(--accent-text);
}
.empty {
  margin: 6px 10px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-muted);
}
</style>
