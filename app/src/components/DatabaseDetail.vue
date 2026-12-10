<script setup lang="ts">
// One database (mockup board 5, right pane): facts, back up, snapshots with roll back, drop.
import { revealItemInDir } from "@tauri-apps/plugin-opener";
import { AlertTriangle, Camera, FolderOpen, MoreHorizontal, RotateCcw, Trash2 } from "lucide-vue-next";
import { computed, nextTick, ref, toRef, watch } from "vue";
import { requireApi } from "../core";
import { formatSize, formatWhen } from "../format";
import { asProblem, useJobRunner } from "../jobs";
import { useDatabases, useSnapshots } from "../queries";
import DButton from "./ui/DButton.vue";
import DiagnosticsButton from "./DiagnosticsButton.vue";
import DToggle from "./ui/DToggle.vue";

// snapshotRequest: bumped by Ctrl Shift S or the palette to take an unlabelled snapshot now.
const props = defineProps<{ name: string; snapshotRequest?: number }>();
const emit = defineEmits<{ dropped: []; snapshotRequested: [] }>();

const databases = useDatabases();
const snapshots = useSnapshots(toRef(props, "name"));
const { busy, progress, problem, run } = useJobRunner<"snapshot" | "backup" | "rollback">();
// A roll back renames the database aside for a moment; a list read then lacks it. Keep showing what we knew.
const known = ref<NonNullable<typeof databases.data.value>[number] | null>(null);
const database = computed(() => {
  const found = databases.data.value?.find((d) => d.name === props.name);
  return found ?? (busy.value && known.value?.name === props.name ? known.value : undefined);
});
watch(database, (d) => {
  if (d) known.value = d;
});

const notice = ref<{ text: string; path?: string } | null>(null);
const labelling = ref(false);
const label = ref("");
const labelInput = ref<HTMLInputElement | null>(null);
const confirmRollback = ref<number | null>(null);
const snapshotFirst = ref(true);
const rollbackName = ref("");
const confirmDelete = ref<number | null>(null);
const menuOpen = ref(false);
const dropping = ref(false);
const dropName = ref("");
const dropProblem = ref<string | null>(null);

watch(
  () => props.name,
  () => {
    notice.value = problem.value = null;
    labelling.value = dropping.value = menuOpen.value = false;
    confirmRollback.value = confirmDelete.value = null;
  },
);

function askRollback(id: number) {
  confirmRollback.value = id;
  rollbackName.value = "";
  snapshotFirst.value = true;
}

const facts = computed(() => {
  const d = database.value;
  if (!d) return "";
  return [d.odoo_version ? `Odoo ${d.odoo_version}` : "Not an Odoo database", formatSize(d.size), `filestore ${formatSize(d.filestore_size)}`].join(" · ");
});

async function openLabel() {
  labelling.value = true;
  label.value = "";
  await nextTick();
  labelInput.value?.focus();
}

async function takeSnapshot(force = false, text = label.value.trim()) {
  labelling.value = false;
  notice.value = null;
  const job = await run(
    "snapshot",
    () =>
      requireApi().POST("/api/v1/databases/{name}/snapshots", {
        params: { path: { name: props.name } },
        body: { label: text || null, force },
      }),
    "The snapshot failed",
  );
  if (job) notice.value = { text: job.message ?? "Snapshot taken" };
  return job !== null;
}

async function backUp() {
  notice.value = null;
  const job = await run(
    "backup",
    () => requireApi().POST("/api/v1/databases/{name}/backup", { params: { path: { name: props.name } } }),
    "The backup failed",
  );
  if (!job) return;
  const { data } = await requireApi().GET("/api/v1/jobs/{job_id}/backup", { params: { path: { job_id: job.id } } });
  notice.value = data ? { text: `Backed up (${formatSize(data.size)})`, path: data.path } : { text: "Backed up" };
}

async function rollBack(id: number) {
  confirmRollback.value = null;
  notice.value = null;
  // The core snapshots the current state after stopping a running instance, then rolls back.
  const keep = snapshotFirst.value;
  const job = await run(
    "rollback",
    () =>
      requireApi().POST("/api/v1/databases/{name}/snapshots/{snapshot_id}/rollback", {
        params: { path: { name: props.name, snapshot_id: id }, query: { confirm: rollbackName.value, snapshot: keep } },
      }),
    "The roll back failed",
  );
  if (job) notice.value = { text: keep ? 'Rolled back. The state before is kept as "Before rollback".' : "Rolled back" };
  void snapshots.refetch();
}

async function deleteSnapshot(id: number) {
  confirmDelete.value = null;
  const { error } = await requireApi().DELETE("/api/v1/databases/{name}/snapshots/{snapshot_id}", {
    params: { path: { name: props.name, snapshot_id: id } },
  });
  if (error) problem.value = asProblem(error, "The snapshot was not deleted");
  void snapshots.refetch();
  void databases.refetch();
}

async function drop() {
  dropProblem.value = null;
  const { error } = await requireApi().DELETE("/api/v1/databases/{name}", {
    params: { path: { name: props.name }, query: { confirm: dropName.value } },
  });
  if (error) {
    dropProblem.value = asProblem(error, "The database was not dropped").title;
    return;
  }
  dropping.value = false;
  await databases.refetch();
  emit("dropped");
}

function startDrop() {
  menuOpen.value = false;
  dropping.value = true;
  dropName.value = "";
  dropProblem.value = null;
}

watch(
  () => props.snapshotRequest,
  (now) => {
    if (!now) return;
    emit("snapshotRequested"); // handled: the parent clears the request so a remount does not repeat it
    if (!busy.value) void takeSnapshot(false, "");
  },
  { immediate: true },
);
</script>

<template>
  <div v-if="database" class="detail">
    <header class="head">
      <div class="title">
        <div class="name-row">
          <h2>{{ database.name }}</h2>
          <span v-if="database.in_use" class="pill pill--ok"><span class="dot" />Used by {{ database.project_name }}</span>
          <span v-else-if="database.project_name" class="pill">{{ database.project_name }}</span>
        </div>
        <p class="sub">{{ facts }}</p>
      </div>
      <DButton :disabled="busy !== null" @click="backUp">Back up</DButton>
      <DButton variant="primary" :disabled="busy !== null" @click="openLabel"><Camera :size="14" />Take snapshot</DButton>
      <div class="menu-wrap" @focusout="(e: FocusEvent) => !(e.currentTarget as Element).contains(e.relatedTarget as Node) && (menuOpen = false)">
        <button type="button" class="icon" aria-label="More actions" :aria-expanded="menuOpen" @click="menuOpen = !menuOpen">
          <MoreHorizontal :size="16" />
        </button>
        <div v-if="menuOpen" class="menu" role="menu">
          <button type="button" role="menuitem" class="menu-item danger" @click="startDrop">Drop database…</button>
        </div>
      </div>
    </header>

    <div v-if="database.mismatch" class="banner banner--warn">
      <AlertTriangle :size="16" />
      <span class="grow">
        Created by Odoo {{ database.odoo_version }}, but {{ database.project_name }} runs {{ database.project_version }}. Opening it
        there needs an upgrade.
      </span>
    </div>

    <form v-if="labelling" class="inline" @submit.prevent="takeSnapshot()">
      <input ref="labelInput" v-model="label" class="input" placeholder="What is this snapshot for? (optional)" aria-label="Snapshot label" />
      <DButton variant="primary" @click="takeSnapshot()">Take snapshot</DButton>
      <DButton variant="ghost" @click="labelling = false">Cancel</DButton>
    </form>

    <form v-if="dropping" class="confirm" @submit.prevent="drop">
      <p>
        <strong>Drop {{ database.name }}?</strong> The database, its filestore and its {{ database.snapshots }} snapshot{{
          database.snapshots === 1 ? "" : "s"
        }}
        are deleted. This cannot be undone.
      </p>
      <p v-if="database.in_use" class="sub warn">Stop {{ database.project_name }} first.</p>
      <div class="inline">
        <input v-model="dropName" class="input mono" :placeholder="`Type ${database.name} to confirm`" aria-label="Database name to confirm" />
        <DButton variant="danger" :disabled="dropName !== database.name || database.in_use" @click="drop">Drop database</DButton>
        <DButton variant="ghost" @click="dropping = false">Cancel</DButton>
      </div>
      <p v-if="dropProblem" class="sub err">{{ dropProblem }}</p>
    </form>

    <p v-if="busy" class="progress" role="status">{{ progress || "Working…" }}</p>
    <div v-else-if="problem" class="banner banner--err" role="alert">
      <AlertTriangle :size="16" />
      <span class="grow">
        <strong>{{ problem.title }}</strong>
        <span v-if="problem.detail" class="sub">{{ problem.detail }}</span>
      </span>
      <DButton v-if="problem.fix?.action === 'force'" size="sm" @click="takeSnapshot(true)">{{ problem.fix.label }}</DButton>
      <DiagnosticsButton />
    </div>
    <div v-else-if="notice" class="banner" role="status">
      <span class="grow">
        <strong>{{ notice.text }}</strong>
        <span v-if="notice.path" class="sub path mono">{{ notice.path }}</span>
      </span>
      <DButton v-if="notice.path" size="sm" variant="ghost" @click="revealItemInDir(notice.path)"><FolderOpen :size="13" />Show in Explorer</DButton>
    </div>

    <section aria-labelledby="snapshots-title" class="section">
      <div class="section-head">
        <h3 id="snapshots-title">Snapshots</h3>
        <span class="sub">{{ snapshots.data.value?.length ?? 0 }} · instant copies inside PostgreSQL</span>
      </div>
      <div class="panel">
        <p v-if="snapshots.isError.value" class="row sub">{{ snapshots.error.value?.message }}</p>
        <p v-else-if="snapshots.data.value && !snapshots.data.value.length" class="row sub">
          No snapshots yet. Take one before you try something you may want to undo.
        </p>
        <div v-for="(snap, i) in snapshots.data.value ?? []" :key="snap.id" class="row-group">
          <div class="row">
            <span class="marker" :class="{ latest: i === 0 }" aria-hidden="true" />
            <div class="grow">
              <div class="row-title">{{ snap.label || "Untitled snapshot" }}</div>
              <div class="sub">
                {{ formatWhen(snap.created_at) }} · {{ snap.source }} · {{ formatSize(snap.size) }}{{ snap.has_filestore ? "" : " · no filestore" }}
              </div>
            </div>
            <template v-if="confirmDelete === snap.id">
              <DButton size="sm" variant="danger" @click="deleteSnapshot(snap.id)">Delete</DButton>
              <DButton size="sm" variant="ghost" @click="confirmDelete = null">Keep</DButton>
            </template>
            <template v-else>
              <button type="button" class="icon icon--sm" aria-label="Delete snapshot" title="Delete snapshot" :disabled="busy !== null" @click="confirmDelete = snap.id">
                <Trash2 :size="13" />
              </button>
              <DButton size="sm" :disabled="busy !== null" @click="askRollback(snap.id)">Roll back</DButton>
            </template>
          </div>
          <form v-if="confirmRollback === snap.id" class="row confirm-row" @submit.prevent="rollbackName === database.name && rollBack(snap.id)">
            <RotateCcw :size="15" class="muted" />
            <div class="grow">
              <div>
                Put {{ database.name }} and its filestore back to this snapshot. Changes since are lost<span v-if="database.in_use">;
                {{ database.project_name }} restarts</span>.
              </div>
              <DToggle v-model="snapshotFirst" label="Snapshot the current state first" hint="so this can be undone" class="toggle" />
              <input
                v-model="rollbackName"
                class="input mono confirm-name"
                :placeholder="`Type ${database.name} to confirm`"
                aria-label="Database name to confirm the roll back"
                spellcheck="false"
              />
            </div>
            <DButton size="sm" variant="danger" :disabled="rollbackName !== database.name" @click="rollBack(snap.id)">Roll back</DButton>
            <DButton size="sm" variant="ghost" @click="confirmRollback = null">Cancel</DButton>
          </form>
        </div>
      </div>
    </section>
  </div>
  <div v-else-if="!databases.isPending.value" class="missing" role="status">
    <p v-if="databases.isError.value">{{ databases.error.value?.message }}</p>
    <p v-else>{{ name }} was not found on the PostgreSQL server.</p>
    <p v-if="problem && !databases.isError.value" class="err">{{ problem.title }}</p>
  </div>
  <p v-else-if="databases.data.value" class="sub">No database named {{ name }}.</p>
</template>

<style scoped>
.missing {
  color: var(--text-3);
}
.missing p {
  margin: 0 0 6px;
}
.missing .err {
  color: var(--err-text);
}
.detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.title {
  flex: 1;
  min-width: 0;
}
.name-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.3px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  user-select: text;
}
h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}
.sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.sub.warn {
  color: var(--warn-text);
}
.sub.err {
  color: var(--err-text);
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  height: 22px;
  padding: 0 8px;
  border-radius: 11px;
  background: var(--bg-hover);
  color: var(--text-3);
  font-size: 12px;
  font-weight: 600;
}
.pill--ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}
.dot {
  width: 6px;
  height: 6px;
  border-radius: 3px;
  background: var(--ok);
}
.icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  background: var(--bg);
  color: var(--text-2);
  cursor: pointer;
}
.icon--sm {
  width: 28px;
  height: 28px;
  border-color: transparent;
  color: var(--text-muted);
}
.icon:hover:not(:disabled) {
  background: var(--bg-hover);
}
.icon:disabled {
  opacity: 0.5;
  cursor: default;
}
.menu-wrap {
  position: relative;
}
.menu {
  position: absolute;
  right: 0;
  top: 36px;
  z-index: 10;
  min-width: 180px;
  padding: 4px;
  border-radius: var(--radius);
  background: var(--bg);
  box-shadow: var(--shadow-raised), 0 8px 24px rgba(24, 24, 27, 0.12);
}
.menu-item {
  display: block;
  width: 100%;
  padding: 7px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.menu-item:hover {
  background: var(--bg-hover);
}
.menu-item.danger {
  color: var(--err-text);
}
.inline {
  display: flex;
  align-items: center;
  gap: 8px;
}
.input {
  flex: 1;
  min-width: 0;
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
.confirm {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--err-border);
  border-radius: var(--radius-lg);
  background: var(--err-subtle);
}
.confirm p {
  margin: 0;
}
.progress {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-3);
}
.banner {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px 10px 14px;
  border: 1px solid var(--accent-border);
  border-radius: var(--radius-lg);
  background: var(--accent-subtle);
  color: var(--accent);
}
.banner--err {
  border-color: var(--err-border);
  background: var(--err-bg);
  color: var(--err-text);
}
.banner--warn {
  border-color: var(--warn-border);
  background: var(--warn-bg);
  color: var(--warn-text);
}
.banner .grow {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
  color: var(--text);
  user-select: text;
}
.banner .sub {
  margin: 0;
}
.path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.section-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.section-head .sub {
  margin: 0;
}
.panel {
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.row-group {
  border-bottom: 1px solid var(--divider);
}
.row-group:last-child {
  border-bottom: 0;
}
.row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0;
  padding: 11px 16px;
}
.grow {
  flex: 1;
  min-width: 0;
}
.row-title {
  font-weight: 600;
}
.row .sub {
  margin-top: 2px;
}
.marker {
  flex: none;
  width: 8px;
  height: 8px;
  border: 1.5px solid var(--idle);
  border-radius: 4px;
}
.marker.latest {
  border-color: var(--ok);
  background: var(--ok);
}
.confirm-row {
  align-items: flex-start;
  background: var(--err-subtle);
  border-top: 1px solid var(--divider);
}
.muted {
  margin-top: 2px;
  color: var(--text-muted);
}
.toggle {
  margin-top: 8px;
}
.confirm-name {
  display: block;
  width: 100%;
  max-width: 340px;
  margin-top: 8px;
}
</style>
