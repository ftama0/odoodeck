<script setup lang="ts">
// Project workspace (mockup board 1): header with instance controls, tabs, and the log dock.
import { useQueryClient } from "@tanstack/vue-query";
import { openUrl, revealItemInDir } from "@tauri-apps/plugin-opener";
import { AlertTriangle, ArrowUpCircle, ExternalLink, FolderOpen, GitBranch, Play, RotateCw, Square } from "lucide-vue-next";
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import ConfigPanel from "../components/ConfigPanel.vue";
import DatabaseDetail from "../components/DatabaseDetail.vue";
import GitPanel from "../components/GitPanel.vue";
import LogDock from "../components/LogDock.vue";
import ModulesPanel from "../components/ModulesPanel.vue";
import SmartUpgrade from "../components/SmartUpgrade.vue";
import DButton from "../components/ui/DButton.vue";
import DiagnosticsButton from "../components/DiagnosticsButton.vue";
import DTabs from "../components/ui/DTabs.vue";
import StatusDot from "../components/ui/StatusDot.vue";
import { requireApi } from "../core";
import { waitForJob } from "../events";
import type { InstanceOut } from "../live";
import { problemMessage, useInstance, useProjectDetail, useProjects, useUpgradePlan } from "../queries";
import { useCommands } from "../stores/commands";
import { useLogs } from "../stores/logs";

type Problem = { code?: string; title: string; detail?: string };
type Hint = { text: string; action?: "rebuild" | "health" | "logs" | "settings" };

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "logs", label: "Logs" },
  { id: "modules", label: "Modules" },
  { id: "database", label: "Database" },
  { id: "git", label: "Git" },
  { id: "config", label: "Configuration" },
];

// What to do about each failure the core reports (spec: Error codes).
const HINTS: Record<string, Hint> = {
  PORT_IN_USE: { text: "Another program holds this port. Stop it, or set http_port under [server] in project.toml." },
  NO_FREE_PORT: { text: "Every port in the pool is taken. Stop an instance you no longer need." },
  PG_UNREACHABLE: { text: "Check that the PostgreSQL service is running.", action: "health" },
  PG_AUTH_FAILED: { text: "Save the right PostgreSQL password in Settings, then start again.", action: "settings" },
  VENV_BROKEN: { text: "A package is missing from the Python environment.", action: "rebuild" },
  VENV_PYTHON_TOO_OLD: { text: "The environment was built with an older Python than this Odoo needs.", action: "rebuild" },
  VENV_NOT_EMPTY: { text: "The venv folder holds files OdooDeck did not create. Move them away first." },
  UV_FAILED: { text: "A requirement failed to install. The log shows which one.", action: "logs" },
  UV_MISSING: { text: "uv was not found.", action: "health" },
  ODOO_SOURCE_MISSING: { text: "The Odoo source folder named in project.toml does not exist." },
  START_TIMEOUT: { text: "Odoo didn't answer. The log usually says why.", action: "logs" },
  EXITED: { text: "The log shows why Odoo stopped.", action: "logs" },
};

const route = useRoute();
const router = useRouter();
const queryClient = useQueryClient();
const logs = useLogs();

const id = computed(() => Number(route.params.id));
const tab = computed({
  get: () => (typeof route.params.tab === "string" && route.params.tab) || "overview",
  set: (t: string) => void router.replace(`/projects/${id.value}/${t}`),
});

const projects = useProjects();
const project = computed(() => projects.data.value?.find((p) => p.id === id.value));
const detail = useProjectDetail(id);
const instance = useInstance(id);
const upgradePlan = useUpgradePlan(id);
const upgradeOpen = ref(false);
const snapshotRequest = ref(0);
const commands = useCommands();
const changed = computed(() => upgradePlan.data.value?.modules.filter((m) => m.action !== "nothing").length ?? 0);

const busy = ref<null | "start" | "restart" | "stop" | "sync" | "gitignore">(null);
const progress = ref("");
const problem = ref<Problem | null>(null);
const gitignore = ref<{ problem: Problem; then: "start" | "restart" } | null>(null);

const state = computed(() => instance.data.value?.state ?? project.value?.state ?? "stopped");
const port = computed(() => instance.data.value?.http_port ?? project.value?.http_port ?? null);
const running = computed(() => state.value === "running");
const active = computed(() => ["starting", "running", "stopping"].includes(state.value));

const failure = computed<Problem | null>(() => {
  if (problem.value) return problem.value;
  const info = instance.data.value;
  if (state.value !== "failed" || !info) return null;
  return { code: info.error_code ?? undefined, title: info.error ?? "Odoo stopped" };
});
const hint = computed(() => (failure.value?.code ? HINTS[failure.value.code] : undefined));

// "Running · 1h 12m" ticks once a minute.
const now = ref(Date.now());
const ticker = setInterval(() => (now.value = Date.now()), 30_000);
const uptime = computed(() => {
  const started = instance.data.value?.started_at;
  if (!started) return "";
  const minutes = Math.max(0, Math.floor((now.value - Date.parse(started)) / 60_000));
  if (minutes < 1) return "just now";
  return minutes < 60 ? `${minutes}m` : `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
});
const pill = computed(() => {
  switch (state.value) {
    case "running":
      return { cls: "ok", text: uptime.value ? `Running · ${uptime.value}` : "Running" };
    case "starting":
      return { cls: "busy", text: "Starting" };
    case "stopping":
      return { cls: "busy", text: "Stopping" };
    case "failed":
      return { cls: "err", text: "Failed" };
    default:
      return { cls: "idle", text: "Stopped" };
  }
});

const envText = computed(() => {
  switch (project.value?.env) {
    case "ready":
      return "venv managed by uv";
    case "outdated":
      return "Requirements changed";
    default:
      return "Built on first start";
  }
});

function asProblem(error: unknown, fallback: string): Problem {
  if (error && typeof error === "object" && "title" in error) return error as Problem;
  return { title: problemMessage(error, fallback) };
}

async function begin(kind: "start" | "restart") {
  problem.value = null;
  busy.value = kind;
  progress.value = kind === "start" ? "Starting" : "Restarting";
  try {
    const params = { params: { path: { project_id: id.value } } };
    const { data, error } =
      kind === "start"
        ? await requireApi().POST("/api/v1/projects/{project_id}/start", params)
        : await requireApi().POST("/api/v1/projects/{project_id}/restart", params);
    if (error || !data) {
      const p = asProblem(error, "Odoo did not start");
      if (p.code === "GITIGNORE_DECISION") gitignore.value = { problem: p, then: kind };
      else problem.value = p;
      return;
    }
    const job = await waitForJob(data.id, (j) => (progress.value = j.message ?? progress.value));
    if (job.state !== "done") problem.value = { code: job.error_code ?? undefined, title: job.error ?? "Odoo did not start" };
  } catch (e) {
    problem.value = asProblem(e, "Odoo did not start");
  } finally {
    busy.value = null;
  }
}

async function stop() {
  problem.value = null;
  busy.value = "stop";
  try {
    const { data, error } = await requireApi().POST("/api/v1/projects/{project_id}/stop", {
      params: { path: { project_id: id.value } },
    });
    if (error || !data) throw error ?? new Error("Odoo did not stop");
    queryClient.setQueryData<InstanceOut>(["instance", id.value], data);
  } catch (e) {
    problem.value = asProblem(e, "Odoo did not stop");
  } finally {
    busy.value = null;
  }
}

async function decideGitignore(decision: "add" | "skip") {
  const pending = gitignore.value;
  if (!pending) return;
  busy.value = "gitignore";
  try {
    const { error } = await requireApi().POST("/api/v1/projects/{project_id}/gitignore", {
      params: { path: { project_id: id.value } },
      body: { decision },
    });
    if (error) throw error;
    gitignore.value = null;
  } catch (e) {
    problem.value = asProblem(e, "The choice was not saved");
    return;
  } finally {
    busy.value = null;
  }
  await begin(pending.then);
}

async function sync(recreate: boolean) {
  problem.value = null;
  busy.value = "sync";
  progress.value = recreate ? "Rebuilding the environment" : "Syncing the environment";
  try {
    const { data, error } = await requireApi().POST("/api/v1/projects/{project_id}/env/sync", {
      params: { path: { project_id: id.value } },
      body: { recreate },
    });
    if (error || !data) throw error ?? new Error("The sync did not start");
    const job = await waitForJob(data.id, (j) => (progress.value = j.message ?? progress.value));
    if (job.state !== "done") problem.value = { code: job.error_code ?? undefined, title: job.error ?? "The sync failed" };
  } catch (e) {
    problem.value = asProblem(e, "The sync failed");
  } finally {
    busy.value = null;
    void queryClient.invalidateQueries({ queryKey: ["projects"] });
  }
}

function runHint(action: Hint["action"]) {
  if (action === "rebuild") void sync(true);
  else if (action === "health") void router.push("/health");
  else if (action === "logs") tab.value = "logs";
  else if (action === "settings") void router.push("/settings");
}

function openSite() {
  if (port.value) void openUrl(`http://localhost:${port.value}`);
}

function onKey(event: KeyboardEvent) {
  if (!event.ctrlKey || event.altKey) return;
  const key = event.key.toLowerCase();
  if (key === "j" && !event.shiftKey) {
    event.preventDefault();
    if (tab.value === "logs") tab.value = "overview";
    else logs.dockOpen = !logs.dockOpen;
  } else if (key === "u" && event.shiftKey) {
    event.preventDefault();
    if (!busy.value) upgradeOpen.value = true;
  } else if (key === "s" && event.shiftKey) {
    event.preventDefault();
    snapshot();
  } else if (key === "r" && event.shiftKey) {
    event.preventDefault(); // also keeps the webview from reloading
    if (running.value && !busy.value) void begin("restart");
  }
}

onMounted(() => window.addEventListener("keydown", onKey));
onUnmounted(() => {
  window.removeEventListener("keydown", onKey);
  clearInterval(ticker);
});

function snapshot() {
  if (!detail.data.value?.database) {
    problem.value = { title: "project.toml names no database", detail: "Set one on the Database tab first." };
    return;
  }
  tab.value = "database";
  snapshotRequest.value += 1;
}

// What the command palette asked of this project (spec: Shortcuts). Waits until the project has loaded.
watch(
  [() => commands.intent, project, () => detail.data.value],
  () => {
    if (!project.value || commands.intent?.projectId !== id.value) return;
    if (commands.intent.kind === "snapshot" && !detail.data.value) return;
    const intent = commands.take(id.value);
    if (!intent || busy.value) return;
    if (intent.kind === "start" && !active.value) void begin("start");
    else if (intent.kind === "restart" && running.value) void begin("restart");
    else if (intent.kind === "stop" && active.value) void stop();
    else if (intent.kind === "upgrade") upgradeOpen.value = true;
    else if (intent.kind === "snapshot") snapshot();
  },
  { immediate: true },
);

// Leaving for another project clears what this one showed.
watch(id, () => {
  upgradeOpen.value = false;
  problem.value = null;
  gitignore.value = null;
});
</script>

<template>
  <div v-if="project" class="project">
    <div class="content">
      <div class="head">
        <div class="title">
          <div class="crumb">
            Odoo {{ project.odoo_version }} {{ project.edition === "enterprise" ? "Enterprise" : "Community" }} · Projects
          </div>
          <div class="name-row">
            <h1>{{ project.name }}</h1>
            <span class="pill" :class="`pill--${pill.cls}`"><span class="pill-dot" />{{ pill.text }}</span>
          </div>
        </div>
        <div class="actions">
          <button
            type="button"
            class="icon"
            aria-label="Restart (Ctrl Shift R)"
            title="Restart (Ctrl Shift R)"
            :disabled="!running || !!busy"
            @click="begin('restart')"
          >
            <RotateCw :size="15" />
          </button>
          <DButton
            variant="secondary"
            title="Smart upgrade (Ctrl Shift U)"
            :class="{ changed: changed > 0 }"
            :disabled="!!busy"
            @click="upgradeOpen = true"
          >
            <ArrowUpCircle :size="14" />{{ changed ? `${changed} module${changed === 1 ? "" : "s"} changed` : "Smart upgrade" }}
          </DButton>
          <DButton v-if="active" variant="danger" :disabled="state === 'stopping' || busy === 'stop'" @click="stop">
            <Square :size="11" fill="currentColor" />Stop
          </DButton>
          <DButton v-else variant="secondary" :disabled="!!busy || !!project.error" @click="begin('start')">
            <Play :size="13" />Start
          </DButton>
          <DButton variant="primary" :disabled="!running || !port" @click="openSite">
            Open localhost:{{ port ?? "…" }}<ExternalLink :size="14" />
          </DButton>
        </div>
      </div>

      <p v-if="busy && busy !== 'stop' && busy !== 'gitignore'" class="progress">
        <StatusDot status="busy" />{{ progress }}
      </p>

      <div v-if="project.error" class="banner banner--err" role="alert">
        <AlertTriangle :size="16" />
        <div class="grow"><strong>{{ project.error }}.</strong> <span>{{ project.toml_path }}</span></div>
        <DiagnosticsButton />
      </div>

      <div v-if="gitignore" class="banner banner--accent" role="alertdialog" aria-labelledby="gi-title">
        <GitBranch :size="16" />
        <div class="grow">
          <strong id="gi-title">{{ gitignore.problem.title }}</strong>
          <span class="sub">{{ gitignore.problem.detail }} You are asked once per repository.</span>
        </div>
        <DButton variant="ghost" size="sm" :disabled="busy === 'gitignore'" @click="decideGitignore('skip')">Leave it</DButton>
        <DButton variant="primary" size="sm" :disabled="busy === 'gitignore'" @click="decideGitignore('add')">
          Add to .gitignore
        </DButton>
      </div>

      <div v-if="failure && !busy" class="banner banner--err" role="alert">
        <AlertTriangle :size="16" />
        <div class="grow">
          <strong>{{ failure.title }}</strong>
          <span v-if="failure.detail" class="sub">{{ failure.detail }}</span>
          <span v-if="hint" class="sub">{{ hint.text }}</span>
        </div>
        <DButton v-if="hint?.action === 'rebuild'" size="sm" @click="runHint('rebuild')">Rebuild environment</DButton>
        <DButton v-else-if="hint?.action === 'health'" size="sm" @click="runHint('health')">Open Health</DButton>
        <DButton v-else-if="hint?.action === 'logs' && tab !== 'logs'" size="sm" @click="runHint('logs')">Show log</DButton>
        <DButton v-else-if="hint?.action === 'settings'" size="sm" @click="runHint('settings')">Open Settings</DButton>
        <DiagnosticsButton />
      </div>

      <div v-if="project.env === 'outdated' && !busy" class="banner banner--accent">
        <RotateCw :size="16" />
        <div class="grow">
          <strong>Requirements changed since the environment was built.</strong>
          <span class="sub">Sync installs what changed. A running instance picks it up after a restart.</span>
        </div>
        <DButton variant="primary" size="sm" @click="sync(false)">Sync</DButton>
      </div>

      <DTabs v-model="tab" :tabs="TABS" />

      <template v-if="tab === 'overview'">
        <div class="cards">
          <div class="card">
            <div class="label">Database</div>
            <div class="value">{{ detail.data.value?.database ?? "Not set" }}</div>
            <div class="sub">{{ detail.data.value?.database ? "From project.toml" : "Odoo asks on first visit" }}</div>
          </div>
          <div class="card">
            <div class="label">Address</div>
            <div class="value mono">{{ port ? `localhost:${port}` : "Assigned at start" }}</div>
            <div class="sub">Port assigned automatically</div>
          </div>
          <div class="card">
            <div class="label">Environment</div>
            <div class="value">Python {{ detail.data.value?.python ?? "…" }}</div>
            <div class="sub" :class="{ warn: project.env === 'outdated' }">{{ envText }}</div>
          </div>
          <div class="card">
            <div class="label-row">
              <span class="label">Folder</span>
              <DButton size="sm" variant="ghost" aria-label="Show in Explorer" title="Show in Explorer" @click="revealItemInDir(project.toml_path)">
                <FolderOpen :size="13" />
              </DButton>
            </div>
            <div class="value path mono" :title="detail.data.value?.folder">{{ detail.data.value?.folder ?? "…" }}</div>
          </div>
        </div>

        <section class="panel" aria-labelledby="addons-title">
          <header class="panel-head">
            <h2 id="addons-title">Addons path</h2>
            <span class="sub">generated from project.toml</span>
          </header>
          <p v-if="detail.isError.value" class="panel-row sub">{{ detail.error.value?.message }}</p>
          <div v-for="folder in detail.data.value?.addons_path ?? []" :key="folder.path" class="panel-row">
            <span class="path mono" :title="folder.path">{{ folder.path }}</span>
            <span v-if="!folder.exists" class="chip chip--err">missing</span>
            <span class="chip" :class="{ 'chip--accent': folder.kind === 'enterprise' }">
              {{ folder.kind === "core" ? "Core" : folder.kind === "enterprise" ? "Enterprise" : "Project" }}
            </span>
          </div>
        </section>
      </template>

      <LogDock v-else-if="tab === 'logs'" :project-id="project.id" :running="active" fill />

      <template v-else-if="tab === 'database'">
        <DatabaseDetail
          v-if="detail.data.value?.database"
          :name="detail.data.value.database"
          :snapshot-request="snapshotRequest"
          @snapshot-requested="snapshotRequest = 0"
        />
        <p v-else class="sub">
          project.toml names no database, so Odoo asks on first visit. Create one or restore a backup in
          <RouterLink to="/databases">Databases</RouterLink>.
        </p>
      </template>

      <ModulesPanel v-else-if="tab === 'modules'" :project-id="project.id" @open-tab="tab = $event" />
      <GitPanel v-else-if="tab === 'git'" :project-id="project.id" />
      <ConfigPanel v-else-if="tab === 'config'" :project-id="project.id" @restart="begin('restart')" />
    </div>

    <LogDock v-if="tab !== 'logs'" :project-id="project.id" :running="active" />
    <SmartUpgrade v-model="upgradeOpen" :project-id="project.id" :project-name="project.name" />
  </div>

  <div v-else-if="projects.data.value" class="gone">
    <p>This project is not registered any more.</p>
    <RouterLink to="/import">Import a workspace</RouterLink>
  </div>
</template>

<style scoped>
.changed {
  border-color: var(--accent-border);
  color: var(--accent-text);
}
.project {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.content {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
  gap: 14px;
  padding: 18px 28px 18px;
  overflow: auto;
}
.head {
  display: flex;
  align-items: flex-end;
  gap: 16px;
}
.title {
  flex: 1;
  min-width: 0;
}
.crumb {
  font-size: 12px;
  color: var(--text-muted);
}
.name-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 4px;
}
h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.3px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
  font-weight: 500;
}
.pill-dot {
  width: 6px;
  height: 6px;
  border-radius: 3px;
  background: var(--idle);
}
.pill--ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}
.pill--ok .pill-dot {
  background: var(--ok);
}
.pill--busy {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.pill--busy .pill-dot {
  background: var(--accent);
  animation: pulse 1.2s ease-in-out infinite;
}
.pill--err {
  background: var(--err-bg);
  color: var(--err-text);
}
.pill--err .pill-dot {
  background: var(--err);
}
@keyframes pulse {
  50% {
    opacity: 0.35;
  }
}
.actions {
  display: flex;
  align-items: center;
  gap: 6px;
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
.icon:disabled {
  opacity: 0.5;
  cursor: default;
}
.progress {
  display: flex;
  align-items: center;
  gap: 8px;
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
.banner .grow {
  display: flex;
  flex: 1;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
  color: var(--text);
  user-select: text;
}
.banner strong {
  font-weight: 600;
}
.sub {
  font-size: 12px;
  color: var(--text-3);
}
.sub.warn {
  color: var(--warn-text);
}
.cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
.card {
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
}
.label {
  font-size: 12px;
  color: var(--text-muted);
}
.label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 16px;
}
.value {
  margin: 4px 0 2px;
  font-size: 14px;
  font-weight: 600;
}
.value.mono {
  font-size: 13px;
  font-weight: 500;
}
.path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  user-select: text;
}
.panel {
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  border-bottom: 1px solid var(--divider);
}
h2 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}
.panel-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  padding: 9px 14px;
  border-bottom: 1px solid var(--divider-faint);
}
.panel-row:last-child {
  border-bottom: 0;
}
.panel-row .path {
  flex: 1;
  min-width: 0;
  font-size: 12px;
}
.chip {
  padding: 1px 7px;
  border-radius: 5px;
  background: var(--chip-bg);
  color: var(--text-3);
  font-size: 11.5px;
}
.chip--accent {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.chip--err {
  background: var(--err-bg);
  color: var(--err-text);
}
.gone {
  margin: 28px;
  color: var(--text-3);
}
.gone a {
  color: var(--accent-text);
}
</style>
