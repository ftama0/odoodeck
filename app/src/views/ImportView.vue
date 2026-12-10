<script setup lang="ts">
// First run: import a workspace (spec: Key flows A; mockup board 6).
import { useQueryClient } from "@tanstack/vue-query";
import { open } from "@tauri-apps/plugin-dialog";
import { Check, FolderOpen, TriangleAlert } from "lucide-vue-next";
import { computed, ref } from "vue";
import type { components } from "../api/schema";
import DButton from "../components/ui/DButton.vue";
import DiagnosticsButton from "../components/DiagnosticsButton.vue";
import StatusDot from "../components/ui/StatusDot.vue";
import { requireApi } from "../core";
import { waitForJob } from "../events";
import { problemMessage, useHealth, useProjects } from "../queries";

type Plan = components["schemas"]["ImportPlan"];
type Found = components["schemas"]["ProjectFound"];
type Issue = components["schemas"]["PlanIssue"];
type ApplyResult = components["schemas"]["ApplyResult"];
type Step = "choose" | "scanning" | "review" | "importing" | "done";

const queryClient = useQueryClient();
const health = useHealth();
const projects = useProjects();

const step = ref<Step>("choose");
const folder = ref("");
const error = ref<string | null>(null);
const progress = ref("");
const plan = ref<Plan | null>(null);
const seconds = ref(0);
const selected = ref(new Set<string>());
const result = ref<ApplyResult | null>(null);

const STATUS_LABEL: Record<Found["status"], string> = {
  ready: "Ready",
  needs_setup: "Needs setup",
  unsupported: "Not supported",
};

const rail = computed(() => {
  const order: Step[] = ["choose", "review", "done"];
  const at = order.indexOf(step.value === "scanning" ? "choose" : step.value === "importing" ? "review" : step.value);
  const envOk = !health.data.value?.checks.some((c) => c.status === "error");
  return [
    { label: "Choose folder", state: at > 0 ? "done" : "current" },
    { label: "Review what we found", state: at > 1 ? "done" : at === 1 ? "current" : "todo" },
    { label: "Check environment", state: at === 0 ? "todo" : envOk ? "done" : "current" },
    { label: "Done", state: at === 2 ? "current" : "todo" },
  ] as const;
});

function selectable(p: Found): boolean {
  return p.status !== "unsupported";
}

// A project.toml on disk is kept, but the project still has to be registered here (new machine, teammate's repo).
const samePath = (path: string) => path.replace(/\\/g, "/").toLowerCase();
function registered(p: Found): boolean {
  return !!projects.data.value?.some((x) => samePath(x.toml_path) === samePath(p.toml_path));
}

function issuesOf(p: Found): Issue[] {
  return plan.value?.issues.filter((i) => i.subjects?.includes(p.id)) ?? [];
}

const groups = computed(() => {
  const p = plan.value;
  if (!p) return [];
  const byVersion = new Map<string, Found[]>();
  for (const project of p.projects) {
    const key = project.version_id ?? "";
    byVersion.set(key, [...(byVersion.get(key) ?? []), project]);
  }
  return [...byVersion.entries()]
    .map(([id, projects]) => {
      const version = p.versions.find((v) => v.id === id);
      const venv = projects.find((x) => x.venv_path)?.venv_path;
      const python = p.venvs.find((v) => v.path === venv)?.python;
      return {
        id,
        label: version?.version ?? "No Odoo source found",
        source: version && version.id !== version.version ? version.source_path : null,
        enterprise: projects.some((x) => x.edition === "enterprise"),
        env: venv ? `Python ${python ?? "?"} · venv found` : "No venv yet",
        projects,
      };
    })
    .sort((a, b) => b.label.localeCompare(a.label, undefined, { numeric: true }));
});

const idleVersions = computed(() => {
  const p = plan.value;
  if (!p) return [];
  return p.versions.filter((v) => !p.projects.some((x) => x.version_id === v.id)).map((v) => v.version);
});

const workspaceIssues = computed(() => {
  const ids = new Set(plan.value?.projects.map((p) => p.id));
  return plan.value?.issues.filter((i) => !i.subjects?.some((s) => ids.has(s))) ?? [];
});

function groupState(projects: Found[]): { checked: boolean; mixed: boolean; disabled: boolean } {
  const pickable = projects.filter(selectable);
  const on = pickable.filter((p) => selected.value.has(p.id)).length;
  return { checked: on > 0 && on === pickable.length, mixed: on > 0 && on < pickable.length, disabled: !pickable.length };
}

function toggle(id: string, on: boolean) {
  const next = new Set(selected.value);
  if (on) next.add(id);
  else next.delete(id);
  selected.value = next;
}

function toggleGroup(projects: Found[], on: boolean) {
  const next = new Set(selected.value);
  for (const p of projects.filter(selectable)) {
    if (on) next.add(p.id);
    else next.delete(p.id);
  }
  selected.value = next;
}

function meta(p: Found): string {
  const port = p.project.server?.http_port ?? "auto";
  const parts = [
    `${p.modules.length} module${p.modules.length === 1 ? "" : "s"}`,
    p.project.database?.name ? `database ${p.project.database.name}` : null,
    port === "auto" ? "automatic port" : `port ${port}`,
    p.conf_link === "active" ? "config wired" : p.conf_link === "shared" ? "shares the version's config" : null,
  ];
  return parts.filter(Boolean).join(" · ");
}

async function browse() {
  const picked = await open({ directory: true, multiple: false, title: "Choose your Odoo folder" });
  if (typeof picked === "string") folder.value = picked;
}

async function scan() {
  error.value = null;
  step.value = "scanning";
  progress.value = "Starting the scan…";
  const started = performance.now();
  try {
    const api = requireApi();
    const { data: job, error: err } = await api.POST("/api/v1/workspace/scan", { body: { path: folder.value.trim() } });
    if (err || !job) throw new Error(problemMessage(err, "The scan did not start"));
    const finished = await waitForJob(job.id, (j) => (progress.value = j.message ?? "Scanning…"));
    if (finished.state !== "done") throw new Error(finished.error ?? "The scan stopped");
    const { data, error: planErr } = await api.GET("/api/v1/workspace/scan/{job_id}/plan", {
      params: { path: { job_id: job.id } },
    });
    if (planErr || !data) throw new Error(problemMessage(planErr, "The plan did not load"));
    plan.value = data;
    seconds.value = (performance.now() - started) / 1000;
    selected.value = new Set(data.projects.filter((p) => selectable(p) && !registered(p)).map((p) => p.id));
    step.value = "review";
  } catch (e) {
    error.value = problemMessage(e, "The scan failed");
    step.value = "choose";
  }
}

async function importSelected() {
  if (!plan.value) return;
  error.value = null;
  step.value = "importing";
  try {
    const { data, error: err } = await requireApi().POST("/api/v1/workspace/apply", {
      body: { path: plan.value.root, project_ids: [...selected.value], overwrite: false },
    });
    if (err || !data) throw new Error(problemMessage(err, "The import failed"));
    result.value = data;
    step.value = "done";
    await queryClient.invalidateQueries({ queryKey: ["projects"] });
  } catch (e) {
    error.value = problemMessage(e, "The import failed");
    step.value = "review";
  }
}

function restart() {
  plan.value = null;
  result.value = null;
  error.value = null;
  step.value = "choose";
}
</script>

<template>
  <div class="wizard">
    <aside class="rail" aria-label="Setup steps">
      <div>
        <div class="welcome">Welcome to OdooDeck</div>
        <p class="lead">Bring your existing Odoo folders in. Nothing is moved or copied.</p>
      </div>
      <ol class="steps">
        <li v-for="(s, i) in rail" :key="s.label" :aria-current="s.state === 'current' ? 'step' : undefined">
          <span class="bullet" :class="`bullet--${s.state}`">
            <Check v-if="s.state === 'done'" :size="12" :stroke-width="3" />
            <template v-else>{{ i + 1 }}</template>
          </span>
          <span :class="`label--${s.state}`">{{ s.label }}</span>
        </li>
      </ol>
      <div class="grow" />
      <div class="tip">
        OdooDeck writes one <span class="mono strong">project.toml</span> per project. Remove it any time to undo.
      </div>
    </aside>

    <main class="content">
      <div class="scroll">
        <!-- 1 · Choose folder -->
        <template v-if="step === 'choose' || step === 'scanning'">
          <header>
            <h1>Choose your Odoo folder</h1>
            <p class="sub">
              Pick the folder that holds your Odoo versions and projects. OdooDeck only reads it until you import.
            </p>
          </header>
          <form class="picker" @submit.prevent="scan">
            <label class="sr-only" for="folder">Folder</label>
            <input
              id="folder"
              v-model="folder"
              class="input mono"
              placeholder="D:\Applications\odoo"
              :disabled="step === 'scanning'"
              spellcheck="false"
            />
            <DButton :disabled="step === 'scanning'" @click="browse"><FolderOpen :size="14" />Browse…</DButton>
            <DButton variant="primary" :disabled="!folder.trim() || step === 'scanning'" @click="scan">Scan</DButton>
          </form>
          <p v-if="step === 'scanning'" class="sub busy"><StatusDot status="busy" />{{ progress }}</p>
          <div v-if="error" class="error" role="alert"><span>{{ error }}</span><DiagnosticsButton /></div>
        </template>

        <!-- 2 · Review -->
        <template v-else-if="(step === 'review' || step === 'importing') && plan">
          <header>
            <h1>Review what we found</h1>
            <p class="sub">
              Scanned <span class="mono strong">{{ plan.root }}</span> in {{ seconds.toFixed(1) }} s ·
              {{ plan.versions.length }} Odoo version{{ plan.versions.length === 1 ? "" : "s" }},
              {{ plan.projects.length }} project{{ plan.projects.length === 1 ? "" : "s" }}
            </p>
          </header>

          <ul v-if="workspaceIssues.length" class="notes">
            <li v-for="issue in workspaceIssues" :key="issue.message">
              <TriangleAlert :size="14" />{{ issue.message }}
            </li>
          </ul>

          <p v-if="!plan.projects.length" class="sub">
            No projects found here. Choose the folder that contains your addon repositories.
          </p>

          <div v-else class="plan">
            <template v-for="group in groups" :key="group.id">
              <div class="group">
                <input
                  type="checkbox"
                  :checked="groupState(group.projects).checked"
                  :indeterminate="groupState(group.projects).mixed"
                  :disabled="groupState(group.projects).disabled"
                  :aria-label="`Include every ${group.label} project`"
                  @change="toggleGroup(group.projects, ($event.target as HTMLInputElement).checked)"
                />
                <span class="strong">{{ group.label }}</span>
                <span class="chip" :class="{ 'chip--accent': group.enterprise }">
                  {{ group.enterprise ? "Enterprise" : "Community" }}
                </span>
                <span v-if="group.source" class="mono path">{{ group.source }}</span>
                <span class="grow muted small">{{ group.env }}</span>
              </div>
              <div
                v-for="p in group.projects"
                :key="p.id"
                class="row"
                :class="{ 'row--warn': issuesOf(p).length && selectable(p) }"
              >
                <input
                  :id="`pick-${p.id}`"
                  type="checkbox"
                  :checked="selected.has(p.id)"
                  :disabled="!selectable(p)"
                  @change="toggle(p.id, ($event.target as HTMLInputElement).checked)"
                />
                <label :for="`pick-${p.id}`" class="grow">
                  <span class="name">{{ p.name }}</span><span class="muted">{{ meta(p) }}</span>
                  <span v-for="issue in issuesOf(p)" :key="issue.code" class="issue" :class="`issue--${issue.severity}`">
                    {{ issue.message }}<template v-if="issue.fix"> — {{ issue.fix.label }}</template>
                  </span>
                </label>
                <span v-if="registered(p)" class="state muted">Already added</span>
                <span v-else-if="p.already_imported" class="state muted">Has project.toml</span>
                <span v-else class="state" :class="`state--${p.status}`">{{ STATUS_LABEL[p.status] }}</span>
              </div>
            </template>
            <div v-if="idleVersions.length" class="group group--last">
              <span class="strong">{{ idleVersions.join(", ") }}</span>
              <span class="grow muted small">Source trees only · no projects yet</span>
            </div>
          </div>

          <section aria-label="Environment" class="env">
            <h2>Environment</h2>
            <div v-if="health.data.value" class="env-grid">
              <div v-for="c in health.data.value.checks" :key="c.id" class="env-card" :class="`env-card--${c.status}`">
                <div class="env-name"><StatusDot :status="c.status" />{{ c.label }}</div>
                <div class="env-detail">{{ c.detail }}</div>
              </div>
            </div>
            <p v-else class="sub">Checking your machine…</p>
          </section>
          <div v-if="error" class="error" role="alert"><span>{{ error }}</span><DiagnosticsButton /></div>
        </template>

        <!-- 4 · Done -->
        <template v-else-if="step === 'done' && result">
          <header>
            <h1>
              Imported {{ result.registered_projects }} project{{ result.registered_projects === 1 ? "" : "s" }}
            </h1>
            <p class="sub">They are in the sidebar. Starting projects arrives in the next milestone.</p>
          </header>
          <ul class="files">
            <li v-for="file in result.written" :key="file"><Check :size="14" class="ok" /><span class="mono">{{ file }}</span></li>
            <li v-for="line in result.skipped" :key="line" class="muted"><span>Skipped {{ line }}</span></li>
          </ul>
        </template>
      </div>

      <footer class="footer">
        <span class="grow muted small">Folders stay where they are. You can import more later.</span>
        <template v-if="step === 'review' || step === 'importing'">
          <DButton :disabled="step === 'importing'" @click="restart">Back</DButton>
          <DButton variant="primary" :disabled="!selected.size || step === 'importing'" @click="importSelected">
            {{ step === "importing" ? "Importing…" : `Import ${selected.size} project${selected.size === 1 ? "" : "s"}` }}
          </DButton>
        </template>
        <template v-else-if="step === 'done'">
          <DButton @click="restart">Import another folder</DButton>
          <RouterLink to="/health" class="link-button">Check health</RouterLink>
        </template>
      </footer>
    </main>
  </div>
</template>

<style scoped>
.wizard {
  display: flex;
  height: 100%;
}
.rail {
  display: flex;
  flex-direction: column;
  gap: 28px;
  width: 280px;
  flex: none;
  padding: 32px 28px;
  background: var(--bg-chrome);
  border-right: 1px solid var(--border);
}
.welcome {
  font-size: 18px;
  font-weight: 600;
  letter-spacing: -0.3px;
}
.lead {
  margin: 6px 0 0;
  color: var(--text-3);
  line-height: 1.5;
}
.steps {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.steps li {
  display: flex;
  align-items: center;
  gap: 12px;
  height: 36px;
}
.bullet {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 600;
}
.bullet--done {
  background: var(--ok);
  color: var(--on-accent);
}
.bullet--current {
  background: var(--accent);
  color: var(--on-accent);
}
.bullet--todo {
  box-shadow: inset 0 0 0 1.5px var(--control-off);
  color: var(--text-muted);
}
.label--done {
  color: var(--text-3);
}
.label--current {
  font-weight: 600;
}
.label--todo {
  color: var(--text-muted);
}
.tip {
  padding: 12px 14px;
  border-radius: var(--radius-lg);
  background: var(--bg);
  box-shadow: 0 0 0 1px var(--border-strong);
  font-size: 12px;
  color: var(--text-3);
  line-height: 1.5;
}
.content {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
}
.scroll {
  display: flex;
  flex: 1;
  min-height: 0;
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
h2 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}
.sub {
  margin: 4px 0 0;
  color: var(--text-muted);
  line-height: 1.5;
  user-select: text;
}
.busy {
  display: flex;
  align-items: center;
  gap: 8px;
}
.picker {
  display: flex;
  gap: 8px;
  max-width: 720px;
}
.input {
  flex: 1;
  height: var(--control-h);
  padding: 0 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  background: var(--bg);
  font-size: 12.5px;
  color: var(--text);
  user-select: text;
}
.input:focus {
  outline: 2px solid var(--accent);
  outline-offset: -1px;
}
.error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
  user-select: text;
}
.notes {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.notes li {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--warn-text);
}
.scroll > * {
  flex: none;
}
.plan {
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.group {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 36px;
  padding: 0 16px;
  background: var(--bg-subtle);
  border-bottom: 1px solid var(--divider);
}
.group--last {
  border-bottom: 0;
}
.row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 10px 16px 10px 16px;
  border-bottom: 1px solid var(--divider);
}
.row:last-child {
  border-bottom: 0;
}
.row--warn {
  background: var(--warn-subtle);
}
.row label {
  display: flex;
  flex-direction: column;
  gap: 3px;
  cursor: pointer;
}
input[type="checkbox"] {
  width: 15px;
  height: 15px;
  margin: 1px 0 0;
  flex: none;
  accent-color: var(--accent);
}
.name {
  font-weight: 500;
}
.issue {
  font-size: 12px;
}
.issue--warning {
  color: var(--warn-text);
}
.issue--error {
  color: var(--err-text);
}
.state {
  font-size: 12px;
  white-space: nowrap;
}
.state--ready {
  color: var(--ok-text);
}
.state--needs_setup {
  color: var(--warn-text);
}
.state--unsupported {
  color: var(--err-text);
}
.chip {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: 10px;
  background: var(--chip-bg);
  color: var(--text-2);
  font-size: 11px;
  font-weight: 600;
}
.chip--accent {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.path {
  font-size: 11.5px;
  color: var(--text-muted);
}
.env {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.env-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 10px;
}
.env-card {
  padding: 11px 13px;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
}
.env-card--warning {
  border-color: var(--warn-border-subtle);
  background: var(--warn-subtle);
}
.env-card--error {
  border-color: var(--err-border);
  background: var(--err-bg);
}
.env-name {
  display: flex;
  align-items: center;
  gap: 7px;
  font-weight: 500;
}
.env-detail {
  margin-top: 3px;
  font-size: 12px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.files {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
  user-select: text;
}
.files li {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ok {
  color: var(--ok);
}
.footer {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 64px;
  flex: none;
  padding: 0 36px;
  border-top: 1px solid var(--divider);
  background: var(--bg-subtle);
}
.link-button {
  display: inline-flex;
  align-items: center;
  height: var(--control-h);
  padding: 0 14px;
  border-radius: var(--radius);
  background: var(--accent);
  color: var(--on-accent);
  font-weight: 500;
  text-decoration: none;
}
.grow {
  flex: 1;
}
.muted {
  color: var(--text-muted);
}
.small {
  font-size: 12px;
}
.strong {
  font-weight: 600;
  color: var(--text);
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
</style>
