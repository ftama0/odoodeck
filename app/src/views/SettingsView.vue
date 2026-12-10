<script setup lang="ts">
// Settings screen (spec: T-36): PostgreSQL login (passwords go to Windows Credential Manager), the PostgreSQL bin
// folder, port pools and the git remotes Odoo is downloaded from. The core checks everything before it writes.
import { useQuery, useQueryClient } from "@tanstack/vue-query";
import { open as pickFolder } from "@tauri-apps/plugin-dialog";
import { AlertTriangle, CheckCircle2, FolderOpen, PlugZap } from "lucide-vue-next";
import { computed, ref, watch } from "vue";
import type { components } from "../api/schema";
import StatusDot from "../components/ui/StatusDot.vue";
import DButton from "../components/ui/DButton.vue";
import DiagnosticsButton from "../components/DiagnosticsButton.vue";
import { api, requireApi } from "../core";
import { asProblem, type Problem } from "../jobs";
import { problemMessage } from "../queries";
import { setTheme, theme, THEME_CHOICES } from "../theme";

type SettingsOut = components["schemas"]["SettingsOut"];
type Draft = {
  pg_host: string;
  pg_port: number | null;
  pg_user: string;
  pg_bin: string;
  http_pool: string;
  gevent_pool: string;
  odoo_remote: string;
  enterprise_remote: string;
};

const queryClient = useQueryClient();
const current = useQuery({
  queryKey: ["settings"],
  enabled: computed(() => api.value !== null),
  queryFn: async () => {
    const { data, error } = await requireApi().GET("/api/v1/settings");
    if (error || !data) throw new Error(problemMessage(error, "The settings did not load"));
    return data;
  },
});

const draft = ref<Draft | null>(null);
const pgPassword = ref("");
const masterPassword = ref("");

function toDraft(s: SettingsOut): Draft {
  return {
    pg_host: s.pg_host,
    pg_port: s.pg_port,
    pg_user: s.pg_user,
    pg_bin: s.pg_bin ?? "",
    http_pool: s.http_pool,
    gevent_pool: s.gevent_pool,
    odoo_remote: s.odoo_remote,
    enterprise_remote: s.enterprise_remote,
  };
}

const changed = computed(() => {
  const s = current.data.value;
  const d = draft.value;
  if (!s || !d) return {};
  const base = toDraft(s);
  const out: Record<string, string | number> = {};
  for (const key of Object.keys(base) as (keyof Draft)[]) {
    if (d[key] !== base[key]) out[key] = key === "pg_port" ? (d.pg_port ?? 5432) : String(d[key] ?? "").trim();
  }
  if (pgPassword.value) out.pg_password = pgPassword.value;
  if (masterPassword.value) out.master_password = masterPassword.value;
  return out;
});
const dirty = computed(() => Object.keys(changed.value).length > 0);

// A reload after a save, or the first load, resets the form; edits in progress stay.
watch(
  () => current.data.value,
  (s) => {
    if (s && (!draft.value || !dirty.value)) draft.value = toDraft(s);
  },
  { immediate: true },
);

// --- save ---
const saving = ref(false);
const problem = ref<Problem | null>(null);
const saved = ref(false);

async function save() {
  if (!dirty.value || saving.value) return;
  saving.value = true;
  problem.value = null;
  saved.value = false;
  try {
    const { data, error } = await requireApi().PATCH("/api/v1/settings", { body: changed.value });
    if (error || !data) {
      problem.value = asProblem(error, "The settings were not saved");
      return;
    }
    pgPassword.value = "";
    masterPassword.value = "";
    draft.value = toDraft(data);
    queryClient.setQueryData(["settings"], data);
    saved.value = true;
    for (const key of ["health", "databases", "versions", "remote-versions", "projects"])
      void queryClient.invalidateQueries({ queryKey: [key] });
  } finally {
    saving.value = false;
  }
}

function discard() {
  if (current.data.value) draft.value = toDraft(current.data.value);
  pgPassword.value = "";
  masterPassword.value = "";
  problem.value = null;
}
watch(changed, () => {
  if (dirty.value) saved.value = false;
});

// --- test the PostgreSQL login, with what is typed, without saving ---
const testing = ref(false);
const tested = ref<{ ok: boolean; text: string; detail?: string | null } | null>(null);
async function testPg() {
  if (!draft.value) return;
  testing.value = true;
  tested.value = null;
  try {
    const { data, error } = await requireApi().POST("/api/v1/settings/test-pg", {
      body: {
        pg_host: draft.value.pg_host.trim() || null,
        pg_port: draft.value.pg_port || null,
        pg_user: draft.value.pg_user.trim() || null,
        pg_password: pgPassword.value || null,
      },
    });
    if (error || !data) {
      const p = asProblem(error, "The login failed");
      tested.value = { ok: false, text: p.title, detail: p.detail };
    } else tested.value = { ok: true, text: `Connected as ${data.user} · PostgreSQL ${data.server_version}` };
  } finally {
    testing.value = false;
  }
}
watch(
  () => [draft.value?.pg_host, draft.value?.pg_port, draft.value?.pg_user, pgPassword.value],
  () => (tested.value = null),
);

async function browsePgBin() {
  if (!draft.value) return;
  const picked = await pickFolder({ directory: true, defaultPath: draft.value.pg_bin || undefined });
  if (typeof picked === "string") draft.value.pg_bin = picked;
}
</script>

<template>
  <div class="screen">
    <div class="scroll">
      <header>
        <h1>Settings</h1>
        <p class="sub">Saved for every project. Passwords go to Windows Credential Manager and are never shown again.</p>
      </header>

      <p v-if="current.isError.value" class="error">{{ current.error.value?.message }}</p>
      <p v-else-if="!draft || !current.data.value" class="sub">Loading…</p>

      <form v-else class="form" @submit.prevent="save">
        <fieldset :disabled="saving">
          <legend>PostgreSQL</legend>
          <div class="row3">
            <label class="field">
              <span>Host</span>
              <input v-model="draft.pg_host" class="input mono" :placeholder="current.data.value.defaults.pg_host" spellcheck="false" />
            </label>
            <label class="field">
              <span>Port</span>
              <input v-model.number="draft.pg_port" class="input mono" type="number" min="1" max="65535" />
            </label>
            <label class="field">
              <span>User <span class="muted">when a project names none</span></span>
              <input v-model="draft.pg_user" class="input mono" :placeholder="current.data.value.defaults.pg_user" spellcheck="false" />
            </label>
          </div>
          <label class="field">
            <span>
              Password
              <span class="muted">{{ current.data.value.pg_password_saved ? `saved for ${current.data.value.pg_user}` : "not saved" }}</span>
            </span>
            <input
              v-model="pgPassword"
              class="input"
              type="password"
              autocomplete="new-password"
              :placeholder="current.data.value.pg_password_saved ? 'Leave empty to keep the saved one' : 'The password of this user'"
            />
          </label>
          <div class="test">
            <DButton size="sm" :disabled="testing" @click="testPg"><PlugZap :size="13" />Test connection</DButton>
            <span v-if="testing" class="sub busy"><StatusDot status="busy" />Connecting…</span>
            <span v-else-if="tested" class="result" :class="tested.ok ? 'ok' : 'err'" role="status">
              <CheckCircle2 v-if="tested.ok" :size="14" /><AlertTriangle v-else :size="14" />
              {{ tested.text }}<span v-if="tested.detail" class="muted"> · {{ tested.detail }}</span>
            </span>
          </div>
        </fieldset>

        <fieldset :disabled="saving">
          <legend>Odoo master password</legend>
          <label class="field">
            <span>
              admin_passwd
              <span class="muted">{{ current.data.value.master_password_saved ? "saved" : "not saved: Odoo's database manager stays open" }}</span>
            </span>
            <input
              v-model="masterPassword"
              class="input"
              type="password"
              autocomplete="new-password"
              :placeholder="current.data.value.master_password_saved ? 'Leave empty to keep the saved one' : 'Protects the database manager'"
            />
          </label>
        </fieldset>

        <fieldset :disabled="saving">
          <legend>PostgreSQL tools</legend>
          <label class="field">
            <span>bin folder <span class="muted">psql, pg_dump, pg_restore; empty uses PATH</span></span>
            <div class="picker">
              <input v-model="draft.pg_bin" class="input mono" placeholder="Found on PATH" spellcheck="false" />
              <DButton @click="browsePgBin"><FolderOpen :size="14" />Browse…</DButton>
            </div>
          </label>
        </fieldset>

        <fieldset :disabled="saving">
          <legend>Port pools</legend>
          <div class="row2">
            <label class="field">
              <span>HTTP</span>
              <input v-model="draft.http_pool" class="input mono" :placeholder="current.data.value.defaults.http_pool" spellcheck="false" />
            </label>
            <label class="field">
              <span>gevent</span>
              <input v-model="draft.gevent_pool" class="input mono" :placeholder="current.data.value.defaults.gevent_pool" spellcheck="false" />
            </label>
          </div>
          <p class="sub">
            Projects set to auto take a port from here when they need a new one. A port a project already has stays
            while it is free. Empty resets to the default.
          </p>
        </fieldset>

        <fieldset :disabled="saving">
          <legend>Download sources</legend>
          <label class="field">
            <span>Odoo</span>
            <input v-model="draft.odoo_remote" class="input mono" :placeholder="current.data.value.defaults.odoo_remote" spellcheck="false" />
          </label>
          <label class="field">
            <span>Enterprise <span class="muted">needs access on GitHub</span></span>
            <input
              v-model="draft.enterprise_remote"
              class="input mono"
              :placeholder="current.data.value.defaults.enterprise_remote"
              spellcheck="false"
            />
          </label>
          <p class="sub">A fork or mirror works too. Empty resets to github.com/odoo.</p>
        </fieldset>

        <div v-if="problem" class="banner banner--err" role="alert">
          <AlertTriangle :size="16" />
          <div class="grow"><strong>{{ problem.title }}</strong><span v-if="problem.detail" class="sub">{{ problem.detail }}</span></div>
          <DiagnosticsButton />
        </div>
        <div v-else-if="saved" class="banner banner--ok" role="status">
          <CheckCircle2 :size="16" /><span class="grow">Saved.</span>
        </div>

        <div class="foot">
          <DButton variant="primary" :disabled="!dirty || saving" @click="save">{{ saving ? "Saving…" : "Save" }}</DButton>
          <DButton :disabled="!dirty || saving" @click="discard">Discard</DButton>
        </div>
      </form>

      <fieldset class="appearance">
        <legend>Appearance</legend>
        <div class="seg" role="radiogroup" aria-label="Theme">
          <label v-for="c in THEME_CHOICES" :key="c.id" :class="{ on: theme === c.id }">
            <input type="radio" name="theme" :value="c.id" :checked="theme === c.id" @change="setTheme(c.id)" />{{ c.label }}
          </label>
        </div>
        <p class="sub">System follows the Windows light or dark setting. Applies right away, on this computer only.</p>
      </fieldset>

      <fieldset class="trouble">
        <legend>Troubleshooting</legend>
        <p class="sub">
          Save a zip to attach to a bug report: OdooDeck and Windows versions, health checks, these settings, Odoo
          versions, projects, recent jobs and the last 500 lines of each log. Passwords and tokens are replaced with
          ***. Paths and project names stay in, so look through it before you share it.
        </p>
        <div><DiagnosticsButton variant="secondary" /></div>
      </fieldset>
    </div>
  </div>
</template>

<style scoped>
.screen {
  display: flex;
  height: 100%;
  min-width: 0;
}
.scroll {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 18px;
  padding: 28px 36px;
  overflow: auto;
}
h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.3px;
}
.sub {
  margin: 4px 0 0;
  color: var(--text-muted);
  line-height: 1.5;
  user-select: text;
}
.muted {
  color: var(--text-muted);
  font-weight: 400;
}
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-width: 760px;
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
fieldset .sub {
  margin: 0;
  font-size: 12px;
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
  grid-template-columns: 2fr 1fr 2fr;
  gap: 10px;
}
.row2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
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
.picker {
  display: flex;
  gap: 8px;
}
.picker .input {
  flex: 1;
}
.test {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 28px;
}
.busy {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
}
.result {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}
.result.ok {
  color: var(--ok-text);
}
.result.err {
  color: var(--err-text);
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
  flex: 1;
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
.error {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
}
.foot {
  display: flex;
  gap: 8px;
}
.appearance,
.trouble {
  max-width: 760px;
  margin-top: 20px;
}
.appearance + .trouble {
  margin-top: 0;
}
.seg {
  display: inline-flex;
  align-self: flex-start;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  overflow: hidden;
}
.seg label {
  padding: 5px 14px;
  font-size: 12.5px;
  cursor: pointer;
}
.seg label + label {
  border-left: 1px solid var(--border-strong);
}
.seg label.on {
  background: var(--accent-soft);
  color: var(--accent-text);
  font-weight: 600;
}
.seg label:has(:focus-visible) {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}
.seg input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}
</style>
