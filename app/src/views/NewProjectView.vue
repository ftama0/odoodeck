<script setup lang="ts">
// New project wizard (spec: T-35): pick an Odoo version, a folder, addons, a Python environment and a database.
// The core checks every change (a dry run) and shows where project.toml goes; Create writes it, registers the
// project and, when asked, creates the database with the project's Odoo.
import { useQueryClient } from "@tanstack/vue-query";
import { open as pickFolder } from "@tauri-apps/plugin-dialog";
import { AlertTriangle, CheckCircle2, FolderOpen, FolderPlus, X } from "lucide-vue-next";
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import type { components } from "../api/schema";
import StatusDot from "../components/ui/StatusDot.vue";
import DButton from "../components/ui/DButton.vue";
import DiagnosticsButton from "../components/DiagnosticsButton.vue";
import { requireApi } from "../core";
import { asProblem, type Problem, useJobRunner } from "../jobs";
import { useDatabases, useVersions } from "../queries";

type NewProjectIn = components["schemas"]["NewProjectIn"];
type Checked = components["schemas"]["NewProjectOut"];
type DbChoice = "new" | "existing" | "none";

const router = useRouter();
const queryClient = useQueryClient();
const versions = useVersions();
const databases = useDatabases();

const versionId = ref<number | null>(null);
const enterprise = ref(false);
const name = ref("");
const parent = ref("");
const addons = ref<string[]>(["."]);
const venv = ref<string>(""); // "" = a new .venv in the project folder
const dbChoice = ref<DbChoice>("new");
const dbName = ref("");
const dbNameTouched = ref(false);
const existingDb = ref("");
const demo = ref(false);

const version = computed(() => versions.data.value?.find((v) => v.id === versionId.value) ?? null);
const hasEnterprise = computed(() => version.value?.trees.some((t) => t.kind === "enterprise" && t.exists) ?? false);

// Defaults follow the chosen version: its usual projects folder, the environment its projects share.
watch(
  () => versions.data.value,
  (list) => {
    if (list?.length && versionId.value === null) versionId.value = list[0].id;
  },
  { immediate: true },
);
watch(version, (v) => {
  if (!v) return;
  parent.value = v.projects_root;
  venv.value = v.venvs?.[0] ?? "";
  enterprise.value = v.edition === "enterprise" && hasEnterprise.value;
});
watch(name, (n) => {
  if (!dbNameTouched.value) dbName.value = n.trim().replace(/[^A-Za-z0-9_.-]/g, "_");
});

function body(): NewProjectIn {
  return {
    name: name.value.trim(),
    version_id: versionId.value ?? 0,
    edition: enterprise.value ? "enterprise" : "community",
    parent: parent.value.trim() || null,
    addons: addons.value,
    venv: venv.value || null,
    database: dbChoice.value === "existing" ? existingDb.value || null : null,
  };
}

// --- the core's check, as you type ---
const checked = ref<Checked | null>(null);
const invalid = ref<Problem | null>(null);
let timer: number | undefined;
let asked = 0;
watch(
  () => JSON.stringify(body()) + dbChoice.value + dbName.value,
  () => {
    window.clearTimeout(timer);
    checked.value = null;
    invalid.value = null;
    if (!name.value.trim() || versionId.value === null) return;
    timer = window.setTimeout(async () => {
      const mine = ++asked;
      const { data, error } = await requireApi().POST("/api/v1/projects", {
        params: { query: { dry_run: true } },
        body: body(),
      });
      if (mine !== asked) return;
      if (error || !data) invalid.value = asProblem(error, "This project can't be created");
      else if (dbChoice.value === "new" && !/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(dbName.value.trim()))
        invalid.value = { title: `${JSON.stringify(dbName.value.trim())} is not a valid database name` };
      else if (dbChoice.value === "new" && databases.data.value?.some((d) => d.name === dbName.value.trim()))
        invalid.value = { title: `A database named ${dbName.value.trim()} already exists`, detail: "Use it, or pick another name." };
      else if (dbChoice.value === "existing" && !existingDb.value) invalid.value = { title: "Choose a database" };
      else checked.value = data;
    }, 300);
  },
);

async function browseParent() {
  const picked = await pickFolder({ directory: true, defaultPath: parent.value || undefined });
  if (typeof picked === "string") parent.value = picked;
}
async function addAddons() {
  const picked = await pickFolder({ directory: true, defaultPath: parent.value || undefined });
  if (typeof picked === "string" && !addons.value.includes(picked)) addons.value = [...addons.value, picked];
}
function removeAddons(i: number) {
  addons.value = addons.value.filter((_, j) => j !== i);
}

// --- create ---
const creating = ref(false);
const problem = ref<Problem | null>(null);
const created = ref<Checked | null>(null);
const dbJob = useJobRunner<"create">();

async function create() {
  if (!checked.value || creating.value) return;
  creating.value = true;
  problem.value = null;
  try {
    const { data, error } = await requireApi().POST("/api/v1/projects", { body: body() });
    if (error || !data) {
      problem.value = asProblem(error, "The project was not created");
      return;
    }
    created.value = data;
    await queryClient.invalidateQueries({ queryKey: ["projects"] });
    await queryClient.invalidateQueries({ queryKey: ["versions"] });
    if (dbChoice.value === "new") {
      const job = await dbJob.run(
        "create",
        () =>
          requireApi().POST("/api/v1/databases", {
            body: { name: dbName.value.trim(), project_id: data.id, demo: demo.value, link: true },
          }),
        "The database was not created",
      );
      await queryClient.invalidateQueries({ queryKey: ["databases"] });
      if (!job) return; // the project exists; show the problem and let them open it
    }
    void router.push(`/projects/${data.id}`);
  } finally {
    creating.value = false;
  }
}

const folder = computed(() => checked.value?.toml_path.replace(/[\\/]project\.toml$/, "") ?? null);
</script>

<template>
  <div class="screen">
    <div class="scroll">
      <header>
        <h1>New project</h1>
        <p class="sub">
          Makes a folder with a <span class="mono">project.toml</span> for an Odoo version you have.
          Already have project folders? <RouterLink to="/import">Import a workspace</RouterLink> instead.
        </p>
      </header>

      <p v-if="versions.isError.value" class="error">{{ versions.error.value?.message }}</p>
      <p v-else-if="versions.data.value && !versions.data.value.length" class="sub">
        No Odoo version yet. <RouterLink to="/versions">Download one</RouterLink> first.
      </p>

      <form v-else-if="versions.data.value" class="form" @submit.prevent="create">
        <fieldset :disabled="creating">
          <legend>Odoo version</legend>
          <div class="cards">
            <label v-for="v in versions.data.value" :key="v.id" class="card" :class="{ on: v.id === versionId }">
              <input v-model="versionId" type="radio" name="version" :value="v.id" />
              <span class="strong">{{ v.version }}</span>
              <span class="muted">{{ v.edition === "enterprise" ? "Community + Enterprise" : "Community" }} · Python {{ v.python }}</span>
            </label>
          </div>
          <div class="seg" role="radiogroup" aria-label="Edition">
            <label :class="{ on: !enterprise }"><input v-model="enterprise" type="radio" :value="false" />Community</label>
            <label :class="{ on: enterprise, off: !hasEnterprise }" :title="hasEnterprise ? '' : 'This version has no Enterprise addons here'">
              <input v-model="enterprise" type="radio" :value="true" :disabled="!hasEnterprise" />Enterprise
            </label>
          </div>
        </fieldset>

        <fieldset :disabled="creating">
          <legend>Name and folder</legend>
          <label class="field">
            <span>Name <span class="muted">also the folder name</span></span>
            <input v-model="name" class="input mono" placeholder="my_project" spellcheck="false" autofocus />
          </label>
          <label class="field">
            <span>Create it in</span>
            <div class="picker">
              <input v-model="parent" class="input mono" spellcheck="false" />
              <DButton @click="browseParent"><FolderOpen :size="14" />Browse…</DButton>
            </div>
          </label>
          <p v-if="folder" class="sub">
            <span class="mono">{{ folder }}</span>
            {{ checked?.created_folder ? "will be made." : "exists: what is in it stays as it is." }}
          </p>
        </fieldset>

        <fieldset :disabled="creating">
          <legend>Addons folders</legend>
          <ul class="list">
            <li v-for="(a, i) in addons" :key="a">
              <span class="grow" :class="{ mono: a !== '.' }">{{ a === "." ? "The project folder itself" : a }}</span>
              <button type="button" class="icon" :aria-label="`Remove ${a}`" @click="removeAddons(i)"><X :size="14" /></button>
            </li>
            <li v-if="!addons.length" class="muted">None: only Odoo's own addons.</li>
          </ul>
          <DButton size="sm" @click="addAddons"><FolderPlus :size="13" />Add folder…</DButton>
        </fieldset>

        <fieldset :disabled="creating">
          <legend>Python environment</legend>
          <label v-for="v in version?.venvs ?? []" :key="v" class="choice">
            <input v-model="venv" type="radio" name="venv" :value="v" />
            <span>Share <span class="mono">{{ v }}</span> <span class="muted">used by this version's projects, ready now</span></span>
          </label>
          <label class="choice">
            <input v-model="venv" type="radio" name="venv" value="" />
            <span>A new <span class="mono">.venv</span> in the project folder <span class="muted">installed on the first start, a few minutes</span></span>
          </label>
        </fieldset>

        <fieldset :disabled="creating">
          <legend>Database</legend>
          <label class="choice">
            <input v-model="dbChoice" type="radio" name="db" value="new" />
            <span>Create a new one <span class="muted">installs base with this project's Odoo</span></span>
          </label>
          <div v-if="dbChoice === 'new'" class="indent">
            <input v-model="dbName" class="input mono" aria-label="New database name" spellcheck="false" @input="dbNameTouched = true" />
            <label class="check"><input v-model="demo" type="checkbox" />Demo data</label>
          </div>
          <label class="choice">
            <input v-model="dbChoice" type="radio" name="db" value="existing" />
            <span>Use an existing one</span>
          </label>
          <div v-if="dbChoice === 'existing'" class="indent">
            <select v-model="existingDb" class="input mono" aria-label="Existing database">
              <option value="" disabled>Choose…</option>
              <option v-for="d in databases.data.value ?? []" :key="d.name" :value="d.name">
                {{ d.name }}{{ d.odoo_version ? ` · ${d.odoo_version}` : "" }}
              </option>
            </select>
          </div>
          <label class="choice">
            <input v-model="dbChoice" type="radio" name="db" value="none" />
            <span>Not now <span class="muted">Odoo asks on the first visit</span></span>
          </label>
        </fieldset>

        <div v-if="invalid && name.trim()" class="banner banner--err" role="alert">
          <AlertTriangle :size="16" />
          <div class="grow"><strong>{{ invalid.title }}</strong><span v-if="invalid.detail" class="sub">{{ invalid.detail }}</span></div>
        </div>
        <div v-if="problem" class="banner banner--err" role="alert">
          <AlertTriangle :size="16" />
          <div class="grow"><strong>{{ problem.title }}</strong><span v-if="problem.detail" class="sub">{{ problem.detail }}</span></div>
          <DiagnosticsButton />
        </div>
        <div v-if="dbJob.busy.value" class="banner banner--busy" role="status">
          <StatusDot status="busy" /><span class="grow">Creating {{ dbName }}… {{ dbJob.progress.value }}</span>
        </div>
        <div v-else-if="created && dbJob.problem.value" class="banner banner--err" role="alert">
          <AlertTriangle :size="16" />
          <div class="grow">
            <strong>{{ created.name }} was created, but its database was not: {{ dbJob.problem.value.title }}</strong>
            <span v-if="dbJob.problem.value.detail" class="sub">{{ dbJob.problem.value.detail }}</span>
          </div>
          <DiagnosticsButton />
          <DButton size="sm" @click="router.push(`/projects/${created.id}`)">Open the project</DButton>
        </div>
        <div v-else-if="created" class="banner banner--ok" role="status">
          <CheckCircle2 :size="16" /><span class="grow">{{ created.name }} created.</span>
        </div>

        <div class="foot">
          <DButton variant="primary" :disabled="!checked || creating || !!created" @click="create">
            {{ dbChoice === "new" ? "Create project and database" : "Create project" }}
          </DButton>
          <DButton :disabled="creating" @click="router.back()">Cancel</DButton>
        </div>
      </form>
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
.strong {
  font-weight: 600;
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
.cards {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 170px;
  padding: 10px 12px;
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  font-size: 12.5px;
  cursor: pointer;
}
.card input,
.seg input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}
.card.on {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.seg {
  display: inline-flex;
  align-self: flex-start;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  overflow: hidden;
}
.seg label {
  padding: 5px 12px;
  font-size: 12.5px;
  cursor: pointer;
}
.seg label.on {
  background: var(--accent-soft);
  color: var(--accent-text);
  font-weight: 600;
}
.seg label.off {
  opacity: 0.45;
  cursor: default;
}
.choice {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12.5px;
  cursor: pointer;
}
.indent {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-left: 22px;
}
.indent .input {
  width: 260px;
}
.check {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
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
.grow {
  flex: 1;
  min-width: 0;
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
.banner--err {
  background: var(--err-bg);
  color: var(--err-text);
}
.banner--ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}
.banner--busy {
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
.foot {
  display: flex;
  gap: 8px;
}
</style>
