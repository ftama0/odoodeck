<script setup lang="ts">
// Databases (mockup board 5): every database on the server with its project, version and size; the
// selected one's snapshots and actions; restore a backup; create a new one.
import { AlertTriangle, Plus, Search } from "lucide-vue-next";
import { computed, nextTick, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import DatabaseDetail from "../components/DatabaseDetail.vue";
import RestoreZone from "../components/RestoreZone.vue";
import DButton from "../components/ui/DButton.vue";
import DiagnosticsButton from "../components/DiagnosticsButton.vue";
import DToggle from "../components/ui/DToggle.vue";
import { requireApi } from "../core";
import { formatSize } from "../format";
import { useJobRunner } from "../jobs";
import { CoreError, useDatabases, useProjects } from "../queries";

const route = useRoute();
const router = useRouter();
const databases = useDatabases();
const projects = useProjects();

const selected = computed(() => (typeof route.params.name === "string" ? route.params.name : ""));
const filter = ref("");
const creating = ref(false);

const visible = computed(() => {
  const term = filter.value.trim().toLowerCase();
  const list = databases.data.value ?? [];
  return term ? list.filter((d) => `${d.name} ${d.project_name ?? ""}`.toLowerCase().includes(term)) : list;
});
const current = computed(() => databases.data.value?.find((d) => d.name === selected.value));

// Open the first database when none is picked. A picked one that is missing from a list stays picked: during a
// roll back the database is briefly renamed aside, and the detail pane says so if it is really gone.
watch(
  [() => databases.data.value, selected, creating],
  ([list]) => {
    const first = list?.[0];
    if (first && !selected.value && !creating.value) void router.replace(`/databases/${encodeURIComponent(first.name)}`);
  },
  { immediate: true },
);

const listError = computed(() => {
  const error = databases.error.value;
  if (!error) return null;
  const code = error instanceof CoreError ? error.code : undefined;
  if (code === "PG_AUTH_FAILED") return { text: error.message, hint: "Save the PostgreSQL user and password in Settings.", settings: true };
  if (code === "PG_UNREACHABLE") return { text: error.message, hint: "Check that the PostgreSQL service is running.", health: true };
  return { text: error.message };
});

function subtitle(d: NonNullable<typeof databases.data.value>[number]): string {
  if (d.mismatch) return `Created by ${d.odoo_version} · project is ${d.project_version}`;
  return [d.project_name ?? "Not linked to a project", d.odoo_version, formatSize(d.size)].filter(Boolean).join(" · ");
}

function open(name: string) {
  creating.value = false;
  void router.push(`/databases/${encodeURIComponent(name)}`);
}

// --- new database ---
const newName = ref("");
const newProject = ref<number | null>(null);
const demo = ref(false);
const nameInput = ref<HTMLInputElement | null>(null);
const { busy, progress, problem, run } = useJobRunner<"create">();

async function startCreate() {
  creating.value = true;
  problem.value = null;
  newName.value = "";
  newProject.value = current.value?.project_id ?? projects.data.value?.[0]?.id ?? null;
  demo.value = false;
  await nextTick();
  nameInput.value?.focus();
}

async function create() {
  if (!newName.value.trim() || newProject.value === null) return;
  const name = newName.value.trim();
  const project_id = newProject.value;
  const job = await run(
    "create",
    () => requireApi().POST("/api/v1/databases", { body: { name, project_id, demo: demo.value, link: true } }),
    "The database was not created",
  );
  if (!job) return;
  await databases.refetch();
  open(name);
}
</script>

<template>
  <div class="screen">
    <section aria-label="Database list" class="list">
      <div class="list-head">
        <div class="title-row">
          <h1>Databases</h1>
          <button type="button" class="icon" aria-label="New database" title="New database" @click="startCreate"><Plus :size="15" /></button>
        </div>
        <label class="search">
          <Search :size="14" />
          <input v-model="filter" type="text" placeholder="Filter databases" aria-label="Filter databases" />
        </label>
      </div>

      <div v-if="listError" class="list-error" role="alert">
        <p>{{ listError.text }}</p>
        <p v-if="listError.hint" class="sub">{{ listError.hint }}</p>
        <RouterLink v-if="listError.health" to="/health">Open Health</RouterLink>
        <RouterLink v-if="listError.settings" to="/settings">Open Settings</RouterLink>
        <DButton size="sm" @click="databases.refetch()">Try again</DButton>
        <DiagnosticsButton />
      </div>
      <p v-else-if="databases.isLoading.value" class="empty">Loading…</p>
      <p v-else-if="databases.data.value && !databases.data.value.length" class="empty">No databases yet.</p>
      <ul v-else class="rows">
        <li v-for="d in visible" :key="d.name">
          <button type="button" class="row" :class="{ active: d.name === selected && !creating }" @click="open(d.name)">
            <span class="grow">
              <span class="row-name" :class="{ unlinked: !d.project_name }">{{ d.name }}</span>
              <span class="row-sub" :class="{ warn: d.mismatch }">{{ subtitle(d) }}</span>
            </span>
            <span v-if="d.in_use" class="badge">In use</span>
            <AlertTriangle v-else-if="d.mismatch" :size="15" class="warn-icon" aria-label="Version mismatch" />
          </button>
        </li>
      </ul>
    </section>

    <main class="main">
      <form v-if="creating" class="create" @submit.prevent="create">
        <h2>New database</h2>
        <p class="sub">The project's Odoo creates it and installs base.</p>
        <div class="fields">
          <label class="field">
            <span class="label">Name</span>
            <input ref="nameInput" v-model="newName" class="input mono" aria-label="Database name" :disabled="busy !== null" />
          </label>
          <label class="field">
            <span class="label">Project</span>
            <select v-model="newProject" class="input" :disabled="busy !== null">
              <option v-for="p in projects.data.value ?? []" :key="p.id" :value="p.id">{{ p.name }} · {{ p.odoo_version }}</option>
            </select>
          </label>
        </div>
        <DToggle v-model="demo" label="Load demo data" />
        <div class="actions">
          <DButton variant="primary" :disabled="!newName.trim() || newProject === null || busy !== null" @click="create">Create database</DButton>
          <DButton variant="ghost" :disabled="busy !== null" @click="creating = false">Cancel</DButton>
          <span v-if="busy" class="sub" role="status">{{ progress || "Creating…" }}</span>
        </div>
        <div v-if="problem && !busy" class="error" role="alert">
          <strong>{{ problem.title }}</strong>
          <pre v-if="problem.detail" class="mono">{{ problem.detail }}</pre>
          <DiagnosticsButton />
        </div>
      </form>

      <DatabaseDetail v-else-if="selected" :name="selected" @dropped="router.replace('/databases')" />

      <RestoreZone :project-id="current?.project_id ?? null" @restored="open" />
    </main>
  </div>
</template>

<style scoped>
.screen {
  display: flex;
  height: 100%;
}
.list {
  display: flex;
  flex: none;
  flex-direction: column;
  width: 300px;
  border-right: 1px solid var(--border);
}
.list-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 18px 14px 10px;
}
.title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
h1 {
  flex: 1;
  margin: 0;
  font-size: 17px;
  font-weight: 600;
  letter-spacing: -0.2px;
}
h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.3px;
}
.icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--bg);
  color: var(--text-2);
  cursor: pointer;
}
.icon:hover {
  background: var(--bg-hover);
}
.search {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  color: var(--text-muted);
}
.search input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: none;
  background: transparent;
  font: inherit;
  color: var(--text);
}
.rows {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0 8px 8px;
  overflow: auto;
  list-style: none;
}
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 10px;
  border: 0;
  border-radius: var(--radius);
  background: transparent;
  text-align: left;
  color: inherit;
  cursor: pointer;
}
.row:hover {
  background: var(--bg-hover);
}
.row.active {
  background: var(--accent-selected);
  box-shadow: inset 0 0 0 1px var(--accent-border);
}
.grow {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
}
.row-name {
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row.active .row-name {
  font-weight: 600;
}
.row-name.unlinked {
  color: var(--text-3);
}
.row-sub {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row-sub.warn {
  color: var(--warn-text);
}
.warn-icon {
  flex: none;
  color: var(--warn-text);
}
.badge {
  display: inline-flex;
  flex: none;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: 10px;
  background: var(--ok-bg);
  color: var(--ok-text);
  font-size: 11px;
  font-weight: 600;
}
.empty {
  margin: 0;
  padding: 8px 14px;
  color: var(--text-muted);
}
.list-error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  margin: 0 14px;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
  user-select: text;
}
.list-error p {
  margin: 0;
}
.main {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 22px;
  padding: 22px 26px;
  overflow: auto;
}
.create {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-width: 640px;
}
.sub {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}
.fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.label {
  font-size: 12px;
  color: var(--text-muted);
}
.input {
  height: var(--control-h);
  padding: 0 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  background: var(--bg);
  font: inherit;
  font-size: 12.5px;
  color: var(--text);
  user-select: text;
}
.input:focus {
  outline: 2px solid var(--accent);
  outline-offset: -1px;
}
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.error {
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
  user-select: text;
}
.error pre {
  margin: 6px 0 0;
  font-size: 11.5px;
  white-space: pre-wrap;
  color: var(--text-2);
}
</style>
