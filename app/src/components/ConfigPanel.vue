<script setup lang="ts">
// Project Configuration tab (spec: project workspace, T-34): edit project.toml (database, server, addons folders,
// extra options) with the odoo.conf a start would write shown beside it, secrets masked. Every edit is checked
// by the core (a dry run) before Save is offered; a change applies on the next start.
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { open as pickFolder } from "@tauri-apps/plugin-dialog";
import { AlertTriangle, ArrowDown, ArrowUp, CheckCircle2, FolderPlus, Plus, RotateCw, X } from "lucide-vue-next";
import { computed, ref, toRef, watch } from "vue";
import type { components } from "../api/schema";
import { api, requireApi } from "../core";
import { asProblem, type Problem } from "../jobs";
import { problemMessage } from "../queries";
import DButton from "./ui/DButton.vue";
import DiagnosticsButton from "./DiagnosticsButton.vue";

type ConfigOut = components["schemas"]["ConfigOut"];
type Option = { key: string; value: string };
type Draft = {
  dbName: string;
  dbFilter: string;
  httpAuto: boolean;
  httpPort: number | null;
  geventAuto: boolean;
  geventPort: number | null;
  workers: number;
  dev: string[];
  addons: string[];
  options: Option[];
};

const DEV_FLAGS = [
  { id: "xml", hint: "Reload views from the XML files" },
  { id: "reload", hint: "Restart when Python files change (needs watchdog)" },
  { id: "qweb", hint: "Debug QWeb templates" },
  { id: "werkzeug", hint: "Show tracebacks in the browser" },
  { id: "assets", hint: "Serve web assets unbundled" },
  { id: "all", hint: "Every flag above" },
];

const props = defineProps<{ projectId: number }>();
const emit = defineEmits<{ restart: [] }>();
const id = toRef(props, "projectId");
const queryClient = useQueryClient();

const config = useQuery({
  queryKey: ["config", id],
  enabled: computed(() => api.value !== null),
  queryFn: async () => {
    const { data, error } = await requireApi().GET("/api/v1/projects/{project_id}/config", {
      params: { path: { project_id: id.value } },
    });
    if (error || !data) throw new Error(problemMessage(error, "The configuration did not load"));
    return data;
  },
});

const draft = ref<Draft | null>(null);
const preview = ref<{ conf: string; flags: string[] } | null>(null);
const invalid = ref<Problem | null>(null);
const saving = ref(false);
const saveProblem = ref<Problem | null>(null);
const saved = ref(false);
const checking = ref(false);

function toDraft(c: ConfigOut): Draft {
  const s = c.project.server;
  const http = s?.http_port ?? "auto";
  const gevent = s?.gevent_port ?? "auto";
  return {
    dbName: c.project.database?.name ?? "",
    dbFilter: c.project.database?.filter ?? "",
    httpAuto: http === "auto",
    httpPort: http === "auto" ? null : http,
    geventAuto: gevent === "auto",
    geventPort: gevent === "auto" ? null : gevent,
    workers: s?.workers ?? 0,
    dev: [...(s?.dev ?? [])],
    addons: [...(c.project.paths.addons ?? [])],
    options: Object.entries(c.project.options ?? {}).map(([key, value]) => ({ key, value })),
  };
}

function toPatch(d: Draft) {
  return {
    database: { name: d.dbName.trim() || null, filter: d.dbFilter.trim() || null },
    server: {
      http_port: d.httpAuto || !d.httpPort ? ("auto" as const) : d.httpPort,
      gevent_port: d.geventAuto || !d.geventPort ? ("auto" as const) : d.geventPort,
      workers: d.workers || 0,
      dev: d.dev,
    },
    addons: d.addons,
    options: Object.fromEntries(d.options.filter((o) => o.key.trim()).map((o) => [o.key.trim(), o.value])),
  };
}

const original = computed(() => (config.data.value ? JSON.stringify(toPatch(toDraft(config.data.value))) : ""));
const dirty = computed(() => draft.value !== null && JSON.stringify(toPatch(draft.value)) !== original.value);

// A fresh project, or a reload after a save, resets the form.
watch(
  () => config.data.value,
  (c) => {
    if (c && (!draft.value || !dirty.value)) draft.value = toDraft(c);
  },
  { immediate: true },
);
watch(id, () => {
  draft.value = config.data.value ? toDraft(config.data.value) : null;
  saved.value = false;
  saveProblem.value = null;
});

let timer: number | undefined;
let asked = 0;
watch(
  () => (draft.value ? JSON.stringify(toPatch(draft.value)) : ""),
  () => {
    saved.value = false;
    window.clearTimeout(timer);
    if (!dirty.value) {
      preview.value = null;
      invalid.value = null;
      return;
    }
    timer = window.setTimeout(check, 350);
  },
);

async function check() {
  if (!draft.value) return;
  const mine = ++asked;
  checking.value = true;
  try {
    const { data, error } = await requireApi().PATCH("/api/v1/projects/{project_id}", {
      params: { path: { project_id: id.value }, query: { dry_run: true } },
      body: toPatch(draft.value),
    });
    if (mine !== asked) return;
    if (error || !data) {
      invalid.value = asProblem(error, "The change could not be checked");
      return;
    }
    invalid.value = null;
    preview.value = { conf: data.conf_preview, flags: data.command_flags };
  } catch (e) {
    if (mine === asked) invalid.value = asProblem(e, "The change could not be checked");
  } finally {
    if (mine === asked) checking.value = false;
  }
}

async function save() {
  if (!draft.value) return;
  saving.value = true;
  saveProblem.value = null;
  try {
    const { data, error } = await requireApi().PATCH("/api/v1/projects/{project_id}", {
      params: { path: { project_id: id.value } },
      body: toPatch(draft.value),
    });
    if (error || !data) {
      saveProblem.value = asProblem(error, "project.toml was not saved");
      return;
    }
    draft.value = toDraft(data);
    queryClient.setQueryData(["config", id], data);
    preview.value = null;
    saved.value = true;
    for (const key of ["project", "projects", "modules", "upgrade-plan"])
      void queryClient.invalidateQueries({ queryKey: [key] });
  } catch (e) {
    saveProblem.value = asProblem(e, "project.toml was not saved");
  } finally {
    saving.value = false;
  }
}

function discard() {
  if (config.data.value) draft.value = toDraft(config.data.value);
}

function toggleDev(flag: string) {
  if (!draft.value) return;
  const dev = draft.value.dev;
  draft.value.dev = dev.includes(flag) ? dev.filter((f) => f !== flag) : [...dev, flag];
}

function move(index: number, by: -1 | 1) {
  const list = draft.value?.addons;
  if (!list) return;
  const to = index + by;
  if (to < 0 || to >= list.length) return;
  [list[index], list[to]] = [list[to], list[index]];
}

async function addFolder() {
  const folder = config.data.value?.toml_path.replace(/[\\/][^\\/]+$/, "");
  const picked = await pickFolder({ directory: true, multiple: false, title: "Choose an addons folder", defaultPath: folder });
  if (typeof picked === "string" && draft.value && !draft.value.addons.includes(picked)) draft.value.addons.push(picked);
}

const resolved = (index: number) => config.data.value?.addons_resolved[index];
const shownConf = computed(() => preview.value?.conf ?? config.data.value?.conf_preview ?? "");
const shownFlags = computed(() => preview.value?.flags ?? config.data.value?.command_flags ?? []);
const running = computed(() => config.data.value?.running ?? false);
const extraDev = computed(() => (draft.value?.dev ?? []).filter((f) => !DEV_FLAGS.some((d) => d.id === f)));
</script>

<template>
  <section class="config" aria-label="Configuration">
    <p v-if="config.isError.value" class="error">{{ config.error.value?.message }}</p>
    <p v-else-if="!draft" class="sub">Reading project.toml…</p>

    <template v-else>
      <div v-if="saved && running" class="banner banner--accent" role="status">
        <CheckCircle2 :size="16" />
        <div class="grow"><strong>Saved.</strong><span class="sub">The running instance picks it up after a restart.</span></div>
        <DButton size="sm" variant="primary" @click="emit('restart')"><RotateCw :size="13" />Restart</DButton>
      </div>
      <div v-else-if="saved" class="banner banner--ok" role="status">
        <CheckCircle2 :size="16" /><span class="grow">Saved. It applies on the next start.</span>
      </div>
      <div v-if="saveProblem" class="banner banner--err" role="alert">
        <AlertTriangle :size="16" />
        <div class="grow"><strong>{{ saveProblem.title }}</strong><span v-if="saveProblem.detail" class="sub">{{ saveProblem.detail }}</span></div>
        <DiagnosticsButton />
      </div>

      <div class="layout">
        <form class="form" @submit.prevent="save">
          <fieldset>
            <legend>Database</legend>
            <label class="field">
              <span>Name</span>
              <input v-model="draft.dbName" class="input mono" placeholder="Not set: Odoo asks on first visit" spellcheck="false" />
            </label>
            <label class="field">
              <span>Filter <span class="muted">dbfilter, optional</span></span>
              <input v-model="draft.dbFilter" class="input mono" placeholder="e.g. ^%d$" spellcheck="false" />
            </label>
          </fieldset>

          <fieldset>
            <legend>Server</legend>
            <div class="row3">
              <label class="field">
                <span>HTTP port</span>
                <div class="port">
                  <label class="check"><input v-model="draft.httpAuto" type="checkbox" />Auto</label>
                  <input v-model.number="draft.httpPort" class="input mono" type="number" min="1024" max="65535" :disabled="draft.httpAuto" />
                </div>
              </label>
              <label class="field">
                <span>gevent port</span>
                <div class="port">
                  <label class="check"><input v-model="draft.geventAuto" type="checkbox" />Auto</label>
                  <input v-model.number="draft.geventPort" class="input mono" type="number" min="1024" max="65535" :disabled="draft.geventAuto" />
                </div>
              </label>
              <label class="field">
                <span>Workers <span class="muted">0 = one process</span></span>
                <input v-model.number="draft.workers" class="input mono" type="number" min="0" max="64" />
              </label>
            </div>
            <div class="field">
              <span>Dev flags <span class="muted">--dev</span></span>
              <div class="flags">
                <button
                  v-for="f in DEV_FLAGS"
                  :key="f.id"
                  type="button"
                  class="flag mono"
                  :class="{ on: draft.dev.includes(f.id) }"
                  :aria-pressed="draft.dev.includes(f.id)"
                  :title="f.hint"
                  @click="toggleDev(f.id)"
                >
                  {{ f.id }}
                </button>
                <button v-for="f in extraDev" :key="f" type="button" class="flag mono on" aria-pressed="true" @click="toggleDev(f)">
                  {{ f }}
                </button>
              </div>
            </div>
          </fieldset>

          <fieldset>
            <legend>Addons folders</legend>
            <p class="sub">After the core (and Enterprise) addons, in this order. The first folder that has a module wins.</p>
            <ul class="list">
              <li v-for="(entry, i) in draft.addons" :key="entry">
                <span class="mono ellipsis grow" :title="resolved(i) ?? entry">{{ entry }}</span>
                <button type="button" class="icon" aria-label="Move up" :disabled="i === 0" @click="move(i, -1)"><ArrowUp :size="13" /></button>
                <button type="button" class="icon" aria-label="Move down" :disabled="i === draft.addons.length - 1" @click="move(i, 1)">
                  <ArrowDown :size="13" />
                </button>
                <button type="button" class="icon" aria-label="Remove" @click="draft.addons.splice(i, 1)"><X :size="13" /></button>
              </li>
              <li v-if="!draft.addons.length" class="muted">No project addons folder.</li>
            </ul>
            <DButton size="sm" @click="addFolder"><FolderPlus :size="13" />Add folder</DButton>
          </fieldset>

          <fieldset>
            <legend>Extra odoo.conf options</legend>
            <p class="sub">Written as they are. Passwords go to Credential Manager, never here.</p>
            <div v-for="(o, i) in draft.options" :key="i" class="opt">
              <input v-model="o.key" class="input mono" placeholder="limit_time_real" spellcheck="false" aria-label="Option name" />
              <input v-model="o.value" class="input mono" placeholder="600" spellcheck="false" aria-label="Option value" />
              <button type="button" class="icon" aria-label="Remove option" @click="draft.options.splice(i, 1)"><X :size="13" /></button>
            </div>
            <DButton size="sm" @click="draft.options.push({ key: '', value: '' })"><Plus :size="13" />Add option</DButton>
          </fieldset>
        </form>

        <aside class="side" aria-label="Preview">
          <div class="side-head">
            <h2>odoo.conf</h2>
            <span class="sub">{{ dirty ? (checking ? "Checking…" : "Preview of your changes") : "As a start writes it" }}</span>
          </div>
          <div v-if="invalid" class="banner banner--err" role="alert">
            <AlertTriangle :size="16" />
            <div class="grow"><strong>{{ invalid.title }}</strong><span v-if="invalid.detail" class="sub">{{ invalid.detail }}</span></div>
          </div>
          <pre class="conf" :class="{ stale: !!invalid }">{{ shownConf }}</pre>
          <p class="sub">Start adds <span class="mono">{{ shownFlags.join(" ") }}</span></p>
          <p class="sub path mono" :title="config.data.value?.toml_path">{{ config.data.value?.toml_path }}</p>
        </aside>
      </div>

      <div class="foot">
        <span class="sub grow">Saving rewrites project.toml; comments in it are not kept.</span>
        <DButton :disabled="!dirty || saving" @click="discard">Discard</DButton>
        <DButton variant="primary" :disabled="!dirty || saving || checking || !!invalid" @click="save">
          {{ saving ? "Saving…" : "Save" }}
        </DButton>
      </div>
    </template>
  </section>
</template>

<style scoped>
.config {
  display: flex;
  flex: none; /* the project view is a flex column: don't shrink below the form */
  flex-direction: column;
  gap: 12px;
}
.layout {
  display: grid;
  grid-template-columns: minmax(0, 1.1fr) minmax(300px, 0.9fr);
  gap: 16px;
  align-items: start;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
fieldset {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 12px 14px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
}
fieldset > .btn {
  align-self: flex-start;
}
legend {
  padding: 0 4px;
  font-size: 13px;
  font-weight: 600;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 500;
}
.row3 {
  display: grid;
  grid-template-columns: 1fr 1fr 1fr;
  gap: 10px;
}
.input {
  height: 30px;
  min-width: 0;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--bg);
  font-size: 12.5px;
  color: var(--text);
}
.input:disabled {
  opacity: 0.5;
}
.port {
  display: flex;
  align-items: center;
  gap: 8px;
}
.port .input {
  flex: 1;
}
.check {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-weight: 400;
}
.flags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.flag {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--border-strong);
  border-radius: 13px;
  background: var(--bg);
  font-size: 12px;
  color: var(--text-2);
  cursor: pointer;
}
.flag.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-text);
  font-weight: 600;
}
.list {
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.list li {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 34px;
  padding: 0 6px 0 10px;
  border-bottom: 1px solid var(--border);
  font-size: 12.5px;
}
.list li:last-child {
  border-bottom: 0;
}
.opt {
  display: grid;
  grid-template-columns: 1fr 1fr auto;
  gap: 6px;
  align-items: center;
}
.icon {
  display: inline-flex;
  padding: 4px;
  border: 0;
  border-radius: 5px;
  background: none;
  color: var(--text-muted);
  cursor: pointer;
}
.icon:hover:not(:disabled) {
  background: var(--bg-hover);
}
.icon:disabled {
  opacity: 0.35;
  cursor: default;
}
.side {
  position: sticky;
  top: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.side-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}
.conf {
  max-height: 460px;
  margin: 0;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg-subtle);
  font-family: var(--font-mono);
  font-size: 11.5px;
  white-space: pre-wrap;
  word-break: break-all;
  overflow: auto;
  user-select: text;
}
.conf.stale {
  opacity: 0.5;
}
.foot {
  position: sticky;
  bottom: -18px; /* the project view's bottom padding, so nothing shows below the bar */
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 0 18px;
  border-top: 1px solid var(--border);
  background: var(--bg);
}
.grow {
  flex: 1;
  min-width: 0;
}
.sub {
  margin: 0;
  font-size: 12px;
  font-weight: 400;
  color: var(--text-muted);
}
.muted {
  color: var(--text-muted);
  font-weight: 400;
}
.mono {
  font-family: var(--font-mono);
}
.ellipsis,
.path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
.banner--err {
  background: var(--err-bg);
  color: var(--err-text);
}
.banner--ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}
.banner--accent {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.error {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
}
</style>
