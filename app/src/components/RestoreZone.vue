<script setup lang="ts">
// "Restore a backup" (mockup board 5, spec flow E): drop or browse a .zip / .dump, name it, pick the project,
// then restore with neutralize and an "After restore" snapshot on by default.
import { open } from "@tauri-apps/plugin-dialog";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { AlertTriangle, Upload, X } from "lucide-vue-next";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { requireApi } from "../core";
import { useJobRunner } from "../jobs";
import { useProjects } from "../queries";
import DButton from "./ui/DButton.vue";
import DiagnosticsButton from "./DiagnosticsButton.vue";
import DToggle from "./ui/DToggle.vue";

const props = defineProps<{ projectId?: number | null }>();
const emit = defineEmits<{ restored: [name: string] }>();

const BACKUP = /\.(zip|dump)$/i;
const projects = useProjects();
const { busy, progress, problem, run } = useJobRunner<"restore">();

const file = ref<string | null>(null);
const name = ref("");
const projectId = ref<number | null>(props.projectId ?? null);
const neutralize = ref(true);
const snapshot = ref(true);
const hovering = ref(false);
const refused = ref<string | null>(null);

watch(
  () => props.projectId,
  (id) => {
    if (!file.value) projectId.value = id ?? null;
  },
);

const fileName = computed(() => file.value?.split(/[\\/]/).pop() ?? "");
const blocked = computed(() => {
  if (!name.value.trim()) return "Name the new database.";
  if (neutralize.value && projectId.value === null) return "Neutralize runs a project's Odoo: pick the project, or turn it off.";
  return null;
});

/** Odoo's rule for names: letters, digits, _ . - and a letter or digit first. */
function suggestName(path: string): string {
  const stem = (path.split(/[\\/]/).pop() ?? "").replace(BACKUP, "");
  return stem.replace(/[^a-zA-Z0-9_.-]/g, "_").replace(/^[^a-zA-Z0-9]+/, "").slice(0, 63);
}

function choose(path: string) {
  if (!BACKUP.test(path)) {
    refused.value = "Drop an Odoo backup: a .zip from the database manager or a .dump file.";
    return;
  }
  refused.value = null;
  problem.value = null;
  file.value = path;
  name.value = suggestName(path);
}

async function browse() {
  const picked = await open({
    multiple: false,
    directory: false,
    title: "Choose an Odoo backup",
    filters: [{ name: "Odoo backup", extensions: ["zip", "dump"] }],
  });
  if (typeof picked === "string") choose(picked);
}

function clear() {
  file.value = null;
  problem.value = null;
}

async function restore() {
  if (!file.value || blocked.value) return;
  const job = await run(
    "restore",
    () =>
      requireApi().POST("/api/v1/databases/restore", {
        body: {
          file: file.value as string,
          name: name.value.trim(),
          project_id: projectId.value,
          neutralize: neutralize.value,
          snapshot: snapshot.value,
          link: true,
        },
      }),
    "The restore failed",
  );
  if (!job) return;
  const restored = name.value.trim();
  file.value = null;
  emit("restored", restored);
}

// Files dragged onto the window arrive as paths through Tauri, not as browser drop events.
let unlisten: (() => void) | null = null;
onMounted(async () => {
  const stop = await getCurrentWebview().onDragDropEvent((event) => {
    if (busy.value) return;
    if (event.payload.type === "over" || event.payload.type === "enter") hovering.value = true;
    else if (event.payload.type === "leave") hovering.value = false;
    else if (event.payload.type === "drop") {
      hovering.value = false;
      const [first] = event.payload.paths;
      if (first) choose(first);
    }
  });
  if (unlisten === null) unlisten = stop;
  else stop(); // unmounted while we waited
});
onUnmounted(() => {
  unlisten?.();
  unlisten = () => {};
});
</script>

<template>
  <section aria-labelledby="restore-title" class="restore">
    <h3 id="restore-title">Restore a backup</h3>

    <div v-if="!file" class="zone" :class="{ hovering }">
      <span class="badge" aria-hidden="true"><Upload :size="18" /></span>
      <div class="grow">
        <div class="strong">Drop an Odoo backup here</div>
        <div class="sub">
          .zip from the database manager or a .dump file · or
          <button type="button" class="link" @click="browse">browse</button>
        </div>
      </div>
    </div>

    <form v-else class="form" @submit.prevent="restore">
      <div class="file">
        <span class="mono path" :title="file">{{ fileName }}</span>
        <button type="button" class="clear" aria-label="Choose another file" :disabled="busy !== null" @click="clear"><X :size="14" /></button>
      </div>
      <div class="fields">
        <label class="field">
          <span class="label">New database</span>
          <input v-model="name" class="input mono" aria-label="New database name" :disabled="busy !== null" />
        </label>
        <label class="field">
          <span class="label">For project</span>
          <select v-model="projectId" class="input" :disabled="busy !== null">
            <option :value="null">No project</option>
            <option v-for="p in projects.data.value ?? []" :key="p.id" :value="p.id">{{ p.name }} · {{ p.odoo_version }}</option>
          </select>
        </label>
      </div>
      <div class="toggles">
        <DToggle v-model="neutralize" label="Neutralize after restore" hint="mail, crons, payments off" />
        <DToggle v-model="snapshot" label="Snapshot right after" hint="clean starting point" />
      </div>
      <div class="actions">
        <DButton variant="primary" :disabled="blocked !== null || busy !== null" @click="restore">Restore</DButton>
        <span v-if="busy" class="sub" role="status">{{ progress || "Restoring…" }}</span>
        <span v-else-if="blocked" class="sub">{{ blocked }}</span>
      </div>
    </form>

    <p v-if="refused" class="sub warn">{{ refused }}</p>
    <div v-if="problem && !busy" class="banner" role="alert">
      <AlertTriangle :size="16" />
      <span class="grow">
        <strong>{{ problem.title }}</strong>
        <span v-if="problem.detail" class="sub">{{ problem.detail }}</span>
      </span>
      <DiagnosticsButton />
    </div>
  </section>
</template>

<style scoped>
.restore {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}
.zone {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 18px;
  border: 1.5px dashed #d4d4d8;
  border-radius: var(--radius-lg);
  background: var(--bg-subtle);
  transition:
    border-color 0.15s,
    background 0.15s;
}
.zone.hovering {
  border-color: var(--accent);
  background: var(--accent-subtle);
}
.badge {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  border-radius: var(--radius-lg);
  background: var(--bg);
  box-shadow: 0 0 0 1px var(--border-strong);
  color: var(--accent);
}
.grow {
  flex: 1;
  min-width: 0;
}
.strong {
  font-weight: 600;
}
.sub {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.sub.warn {
  color: var(--warn-text);
}
.link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--accent-text);
  font-weight: 500;
  cursor: pointer;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
}
.file {
  display: flex;
  align-items: center;
  gap: 8px;
}
.path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}
.clear {
  display: inline-flex;
  padding: 4px;
  border: 0;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text-muted);
  cursor: pointer;
}
.clear:hover:not(:disabled) {
  background: var(--bg-hover);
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
.toggles {
  display: flex;
  flex-wrap: wrap;
  gap: 24px;
}
.actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.actions .sub {
  margin: 0;
}
.banner {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px 10px 14px;
  border: 1px solid #f1c4c4;
  border-radius: var(--radius-lg);
  background: var(--err-bg);
  color: var(--err-text);
}
.banner .grow {
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--text);
  user-select: text;
}
.banner .sub {
  margin: 0;
}
</style>
