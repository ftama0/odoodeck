<script setup lang="ts">
// Project Modules tab (spec: project workspace, T-33): every module on the addons path with its state in the
// project's database. Install or upgrade the selected ones: snapshot, stop, -i/-u, start again.
import { revealItemInDir } from "@tauri-apps/plugin-opener";
import { AlertTriangle, CheckCircle2, Download, FolderOpen, RotateCw, Search, ArrowUpCircle } from "lucide-vue-next";
import { computed, ref, toRef, watch } from "vue";
import type { components } from "../api/schema";
import { requireApi } from "../core";
import { useJobRunner } from "../jobs";
import { useProjectModules } from "../queries";
import DButton from "./ui/DButton.vue";
import DiagnosticsButton from "./DiagnosticsButton.vue";
import DToggle from "./ui/DToggle.vue";

type Module = components["schemas"]["ModuleOut"];
type RunOut = components["schemas"]["ModulesRunOut"];
type Filter = "project" | "installed" | "all";

const props = defineProps<{ projectId: number }>();
const emit = defineEmits<{ "open-tab": [tab: string] }>();
const id = toRef(props, "projectId");
const list = useProjectModules(id);
const job = useJobRunner<"install" | "upgrade" | "rollback">();

const filter = ref<Filter>("project");
const query = ref("");
const selected = ref(new Set<string>());
const snapshot = ref(true);
const result = ref<RunOut | null>(null);
const rolledBack = ref(false);

const FILTERS: { id: Filter; label: string }[] = [
  { id: "project", label: "Project" },
  { id: "installed", label: "Installed" },
  { id: "all", label: "All" },
];
const KIND = { core: "Core", enterprise: "Enterprise", project: "Project" } as const;

const all = computed(() => list.data.value?.modules ?? []);
const database = computed(() => list.data.value?.database ?? null);
const reachable = computed(() => list.data.value?.database_reachable ?? false);
const installed = (m: Module) => m.state === "installed" || m.state === "to upgrade";

const shown = computed(() => {
  const q = query.value.trim().toLowerCase();
  return all.value.filter(
    (m) =>
      (filter.value === "all" || (filter.value === "installed" ? installed(m) : m.kind === "project")) &&
      (!q || m.name.toLowerCase().includes(q) || m.title.toLowerCase().includes(q)),
  );
});
const counts = computed(() => ({
  project: all.value.filter((m) => m.kind === "project").length,
  installed: all.value.filter(installed).length,
  all: all.value.length,
}));

const chosen = computed(() => all.value.filter((m) => selected.value.has(m.name)));
const toInstall = computed(() => chosen.value.filter((m) => !installed(m)).map((m) => m.name));
const toUpgrade = computed(() => chosen.value.filter(installed).map((m) => m.name));
const allShownSelected = computed(() => shown.value.length > 0 && shown.value.every((m) => selected.value.has(m.name)));

// A new project starts with nothing selected.
watch(id, () => {
  selected.value = new Set();
  result.value = null;
  job.problem.value = null;
});

function toggle(name: string) {
  const next = new Set(selected.value);
  if (next.has(name)) next.delete(name);
  else next.add(name);
  selected.value = next;
}

function toggleShown() {
  const next = new Set(selected.value);
  for (const m of shown.value) {
    if (allShownSelected.value) next.delete(m.name);
    else next.add(m.name);
  }
  selected.value = next;
}

function stateText(m: Module): string {
  if (!database.value || !reachable.value) return "Unknown";
  if (!m.state) return "Not listed";
  return m.state.charAt(0).toUpperCase() + m.state.slice(1);
}

function stateTone(m: Module): string {
  if (m.state === "installed") return "ok";
  if (m.state === "to upgrade" || m.state === "to install" || m.state === "to remove") return "warn";
  return "muted";
}

async function run(action: "install" | "upgrade") {
  const names = action === "install" ? toInstall.value : toUpgrade.value;
  if (!names.length) return;
  result.value = null;
  rolledBack.value = false;
  const done = await job.run(
    action,
    () =>
      requireApi().POST("/api/v1/projects/{project_id}/modules/{action}", {
        params: { path: { project_id: id.value, action } },
        body: { modules: names, snapshot: snapshot.value },
      }),
    `The ${action} failed`,
  );
  if (!done) return;
  const { data } = await requireApi().GET("/api/v1/jobs/{job_id}/modules", { params: { path: { job_id: done.id } } });
  result.value = data ?? null;
  selected.value = new Set();
}

const failure = computed(() => (job.busy.value ? null : job.problem.value));
const failedSnapshot = computed(() => {
  const value = failure.value?.data?.snapshot_id;
  return typeof value === "number" ? value : null;
});
const failedTail = computed(() => {
  const value = failure.value?.data?.tail;
  return Array.isArray(value) ? value.join("\n") : (failure.value?.detail ?? "");
});
const failedLog = computed(() => {
  const value = failure.value?.data?.log_path;
  return typeof value === "string" ? value : null;
});

async function rollback() {
  const snap = failedSnapshot.value;
  const name = database.value;
  if (snap === null || !name) return;
  const problem = failure.value;
  const done = await job.run(
    "rollback",
    () =>
      requireApi().POST("/api/v1/databases/{name}/snapshots/{snapshot_id}/rollback", {
        // The user asked for this roll back of the failed run's own snapshot; the failed state is not worth keeping.
        params: { path: { name, snapshot_id: snap }, query: { confirm: name, snapshot: false } },
      }),
    "The roll back failed",
  );
  if (done) {
    rolledBack.value = true;
    job.problem.value = problem; // keep the log in view
  }
}

function dismiss() {
  job.problem.value = null;
  result.value = null;
}
</script>

<template>
  <section class="modules" aria-label="Modules">
    <div class="head">
      <div class="grow">
        <h2>Modules</h2>
        <p class="sub">
          <template v-if="!database">project.toml names no database, so states are unknown.</template>
          <template v-else-if="list.data.value && !reachable">Could not ask {{ database }}; states are unknown.</template>
          <template v-else-if="database">States in {{ database }}. Install and upgrade stop Odoo, run, and start it again.</template>
        </p>
      </div>
      <DButton :disabled="list.isFetching.value || !!job.busy.value" @click="list.refetch()"><RotateCw :size="14" />Refresh</DButton>
    </div>

    <div v-if="!database && list.data.value" class="banner banner--warn">
      <AlertTriangle :size="16" />
      <span class="grow">Set a database for this project to install or upgrade modules.</span>
      <DButton size="sm" @click="emit('open-tab', 'database')">Database tab</DButton>
    </div>

    <div v-if="job.busy.value" class="banner banner--busy" role="status">
      <RotateCw :size="16" class="spin" />
      <div class="grow">
        <strong>{{ job.busy.value === "install" ? "Installing" : job.busy.value === "upgrade" ? "Upgrading" : "Rolling back" }}…</strong>
        <span class="sub mono ellipsis">{{ job.progress.value }}</span>
        <div class="bar"><span :style="{ width: `${Math.round(job.fraction.value * 100)}%` }" /></div>
      </div>
    </div>

    <div v-else-if="result" class="banner banner--ok" role="status">
      <CheckCircle2 :size="16" />
      <div class="grow">
        <strong>{{ result.action === "install" ? "Installed" : "Upgraded" }} {{ result.modules.join(", ") }}.</strong>
        <span class="sub">
          <template v-if="result.started">Odoo started again.</template>
          <template v-else>Odoo was stopped, so it stays stopped.</template>
          <template v-if="result.snapshot_id !== null"> Snapshot {{ result.snapshot_id }} taken first.</template>
        </span>
      </div>
      <DButton size="sm" variant="ghost" @click="dismiss">Dismiss</DButton>
    </div>

    <div v-else-if="failure" class="failure" role="alert">
      <div class="banner banner--err">
        <AlertTriangle :size="16" />
        <div class="grow">
          <strong>{{ failure.title }}</strong>
          <span v-if="rolledBack" class="sub">{{ database }} is back as it was before.</span>
          <span v-else-if="failedSnapshot !== null" class="sub">Odoo is stopped. Roll back to the snapshot, or fix the module and run again.</span>
          <span v-else-if="failure.data?.tail" class="sub">Odoo is stopped. Fix the module and run again.</span>
          <span v-else-if="failure.detail" class="sub">{{ failure.detail }}</span>
        </div>
        <DButton v-if="failedLog" size="sm" variant="ghost" @click="revealItemInDir(failedLog)">Show log</DButton>
        <DButton v-if="failedSnapshot !== null && !rolledBack" size="sm" variant="primary" @click="rollback">Roll back to snapshot</DButton>
        <DiagnosticsButton />
        <DButton size="sm" variant="ghost" @click="dismiss">Dismiss</DButton>
      </div>
      <pre v-if="failedTail && failure.data?.tail" class="log">{{ failedTail }}</pre>
    </div>

    <div class="tools">
      <div class="seg" role="tablist" aria-label="Show">
        <button
          v-for="f in FILTERS"
          :key="f.id"
          type="button"
          role="tab"
          :aria-selected="filter === f.id"
          :class="{ on: filter === f.id }"
          @click="filter = f.id"
        >
          {{ f.label }} <span class="count">{{ counts[f.id] }}</span>
        </button>
      </div>
      <label class="search">
        <Search :size="14" class="muted" />
        <input v-model="query" type="search" placeholder="Filter by name" aria-label="Filter modules by name" />
      </label>
      <span class="grow" />
      <DToggle v-model="snapshot" label="Snapshot first" />
      <DButton :disabled="!toInstall.length || !database || !!job.busy.value" @click="run('install')">
        <Download :size="14" />Install{{ toInstall.length ? ` ${toInstall.length}` : "" }}
      </DButton>
      <DButton variant="primary" :disabled="!toUpgrade.length || !database || !!job.busy.value" @click="run('upgrade')">
        <ArrowUpCircle :size="14" />Upgrade{{ toUpgrade.length ? ` ${toUpgrade.length}` : "" }}
      </DButton>
    </div>

    <p v-if="list.isError.value" class="error">{{ list.error.value?.message }}</p>
    <p v-else-if="list.isLoading.value" class="sub">Reading modules…</p>
    <p v-else-if="!shown.length" class="sub">
      {{ query ? "No module matches the filter." : filter === "installed" ? "No module is installed in this database." : "No modules here." }}
    </p>

    <div v-if="shown.length" class="table" role="table" aria-label="Modules">
      <div class="tr th" role="row">
        <span role="columnheader">
          <input type="checkbox" :checked="allShownSelected" aria-label="Select all shown" :disabled="!!job.busy.value" @change="toggleShown" />
        </span>
        <span role="columnheader">Module</span><span role="columnheader">Version</span>
        <span role="columnheader">State</span><span role="columnheader">From</span><span />
      </div>
      <div v-for="m in shown" :key="m.name" class="tr" role="row" :class="{ picked: selected.has(m.name) }">
        <span>
          <input
            type="checkbox"
            :checked="selected.has(m.name)"
            :aria-label="`Select ${m.name}`"
            :disabled="!!job.busy.value"
            @change="toggle(m.name)"
          />
        </span>
        <span class="name" :title="m.summary ?? m.title">
          <span class="mono tech ellipsis">{{ m.name }}</span>
          <span class="title ellipsis">{{ m.title }}<span v-if="m.application" class="app">App</span></span>
        </span>
        <span class="mono small" :title="m.installed_version ? `In the database: ${m.installed_version}` : undefined">
          {{ m.version ?? "" }}
        </span>
        <span class="state" :class="stateTone(m)">{{ stateText(m) }}</span>
        <span class="muted small">{{ KIND[m.kind] }}</span>
        <span class="act">
          <button type="button" class="icon" aria-label="Show in Explorer" title="Show in Explorer" @click="revealItemInDir(m.path)">
            <FolderOpen :size="13" />
          </button>
        </span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.modules {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.head,
.tools {
  display: flex;
  align-items: center;
  gap: 10px;
}
.head {
  align-items: flex-end;
}
.grow {
  flex: 1;
  min-width: 0;
}
h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}
.sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.muted {
  color: var(--text-muted);
}
.small {
  font-size: 12px;
}
.ellipsis {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.seg {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-chrome);
}
.seg button {
  height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: 6px;
  background: none;
  font: inherit;
  font-size: 12.5px;
  color: var(--text-2);
  cursor: pointer;
}
.seg button.on {
  background: var(--bg-raised);
  color: var(--text);
  font-weight: 600;
  box-shadow: 0 1px 2px rgb(0 0 0 / 8%);
}
.count {
  margin-left: 2px;
  color: var(--text-muted);
  font-weight: 400;
}
.search {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--bg);
}
.search input {
  width: 180px;
  border: 0;
  outline: 0;
  background: none;
  font: inherit;
  font-size: 12.5px;
  color: var(--text);
}
.table {
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}
.tr {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr) 110px 120px 90px 36px;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 0 14px;
  border-bottom: 1px solid var(--border);
}
.tr:last-child {
  border-bottom: 0;
}
.tr.picked {
  background: var(--accent-soft);
}
.th {
  min-height: 32px;
  background: var(--bg-chrome);
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-muted);
}
.name {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.tech {
  font-weight: 600;
  font-size: 12.5px;
}
.title {
  font-size: 12px;
  color: var(--text-muted);
}
.app {
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent-text);
  font-size: 10.5px;
  font-weight: 600;
}
.state {
  font-size: 12.5px;
}
.state.ok {
  color: var(--ok-text);
}
.state.warn {
  color: var(--warn-text);
}
.state.muted {
  color: var(--text-muted);
}
.act {
  display: flex;
  justify-content: flex-end;
}
.icon {
  display: inline-flex;
  padding: 3px;
  border: 0;
  border-radius: 5px;
  background: none;
  color: var(--text-muted);
  cursor: pointer;
}
.icon:hover {
  background: var(--bg-hover);
}
.banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--radius-lg);
}
.banner .grow {
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--text);
}
.banner .sub {
  margin: 0;
}
.banner--err {
  background: var(--err-bg);
  color: var(--err-text);
}
.banner--ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}
.banner--warn {
  background: var(--warn-bg);
  color: var(--warn-text);
}
.banner--busy {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.bar {
  height: 4px;
  margin-top: 4px;
  border-radius: 2px;
  background: var(--bg-hover);
  overflow: hidden;
}
.bar span {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.2s;
}
.spin {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
.failure {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.log {
  max-height: 260px;
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-subtle);
  font-family: var(--font-mono);
  font-size: 11.5px;
  white-space: pre-wrap;
  word-break: break-all;
  overflow: auto;
  user-select: text;
}
.error {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
}
</style>
