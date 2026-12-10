<script setup lang="ts">
// Odoo versions (mockup board 4): installed source trees with update status, and series to download from GitHub.
import { open as pickFolder } from "@tauri-apps/plugin-dialog";
import { Download, FolderOpen, Info, Lock, RotateCw } from "lucide-vue-next";
import { computed, ref } from "vue";
import DButton from "../components/ui/DButton.vue";
import DiagnosticsButton from "../components/DiagnosticsButton.vue";
import { requireApi } from "../core";
import { formatWhen } from "../format";
import { useJobRunner } from "../jobs";
import { useRemoteVersions, useVersions } from "../queries";
import type { components } from "../api/schema";

type VersionOut = components["schemas"]["VersionOut"];
type Edition = "community" | "enterprise";

const versions = useVersions();
const remote = useRemoteVersions();
const { busy, progress, fraction, problem, run } = useJobRunner<string>();
const chosenRoot = ref<string | null>(null);
const root = computed(() => chosenRoot.value ?? remote.data.value?.root ?? null);
const available = ref<HTMLElement | null>(null);

const lastChecked = computed(() => {
  const times = (versions.data.value ?? []).flatMap((v) => v.trees.map((t) => t.checked_at)).filter((t): t is string => !!t);
  return times.length ? times.sort()[times.length - 1] : null;
});

type Status = { text: string; tone: "ok" | "warn" | "err" | "muted"; behind: number };

function status(v: VersionOut): Status {
  const trees = v.trees;
  if (trees.some((t) => !t.exists)) return { text: "Folder missing", tone: "err", behind: 0 };
  const failed = trees.find((t) => t.error);
  if (failed) {
    const text = failed.error_code === "GIT_AUTH_REQUIRED" ? `${failed.kind === "enterprise" ? "Enterprise needs" : "Needs"} GitHub access` : failed.error ?? "Check failed";
    return { text, tone: "err", behind: 0 };
  }
  const git = trees.filter((t) => t.is_git);
  if (!git.length) return { text: "Not a git checkout", tone: "muted", behind: 0 };
  if (git.some((t) => t.behind === null || t.behind === undefined)) return { text: "Not checked yet", tone: "muted", behind: 0 };
  const behind = git.reduce((n, t) => n + (t.behind ?? 0), 0);
  if (behind) return { text: `${behind} commit${behind === 1 ? "" : "s"} behind`, tone: "warn", behind };
  return { text: "Up to date", tone: "ok", behind: 0 };
}

type Card = { version: string; edition: Edition; title: string; sub: string };

const cards = computed<Card[]>(() =>
  (remote.data.value?.versions ?? []).flatMap((v) => {
    const out: Card[] = [];
    if (!v.installed) out.push({ version: v.version, edition: "community", title: `${v.version} Community`, sub: "Shallow clone of github.com/odoo/odoo" });
    if (v.installed !== "enterprise" && v.enterprise_available)
      out.push({
        version: v.version,
        edition: "enterprise",
        title: `${v.version} Enterprise`,
        sub: v.installed ? `Adds enterprise to your ${v.version}` : "Community and Enterprise",
      });
    return out;
  }),
);
const enterpriseAccess = computed(() => remote.data.value?.enterprise_access ?? "ok");

const running = computed(() => {
  const [action, version, edition] = (busy.value ?? "").split(":");
  if (action === "download") return `Downloading ${version} ${edition === "enterprise" ? "Enterprise" : "Community"}`;
  if (action === "update") return `Updating ${version}`;
  return null;
});

async function chooseRoot(): Promise<boolean> {
  const folder = await pickFolder({ directory: true, title: "Folder for Odoo sources" });
  if (typeof folder === "string") chosenRoot.value = folder;
  return typeof folder === "string";
}

async function checkUpdates() {
  await run("check", () => requireApi().POST("/api/v1/versions/check"), "The check did not finish");
}

async function connect() {
  const job = await run("connect", () => requireApi().POST("/api/v1/versions/enterprise/connect"), "GitHub sign-in did not finish");
  if (job) await remote.refetch();
}

async function download(card: Card) {
  if (!root.value && !(await chooseRoot())) return;
  const body = { version: card.version, edition: card.edition, root: root.value };
  await run(`download:${card.version}:${card.edition}`, () => requireApi().POST("/api/v1/versions", { body }), "The download did not finish");
}

async function update(v: VersionOut) {
  await run(
    `update:${v.version}`,
    () => requireApi().POST("/api/v1/versions/{version_id}/update", { params: { path: { version_id: v.id } } }),
    "The update did not finish",
  );
}

function showAvailable() {
  available.value?.scrollIntoView({ behavior: "smooth", block: "start" });
}
</script>

<template>
  <div class="screen">
    <header class="head">
      <div class="grow">
        <h1>Odoo versions</h1>
        <p class="sub">
          Shared source trees used by your projects<template v-if="lastChecked"> · checked against GitHub {{ formatWhen(lastChecked) }}</template>
        </p>
      </div>
      <DButton :disabled="busy !== null || !versions.data.value?.length" @click="checkUpdates"><RotateCw :size="14" />Check for updates</DButton>
      <DButton v-if="enterpriseAccess !== 'ok'" :disabled="busy !== null" @click="connect"><Lock :size="14" />Connect Enterprise</DButton>
      <DButton variant="primary" @click="showAvailable"><Download :size="14" />Add version</DButton>
    </header>

    <section v-if="running" class="progress" aria-label="In progress" role="status">
      <span class="progress-icon"><Download :size="17" /></span>
      <div class="grow">
        <div><strong>{{ running }}</strong> <span class="sub">{{ progress }}</span></div>
        <div class="bar"><div class="fill" :style="{ width: `${Math.round(fraction * 100)}%` }" /></div>
      </div>
      <span class="pct">{{ Math.round(fraction * 100) }}%</span>
    </section>
    <p v-else-if="busy === 'check'" class="sub" role="status">{{ progress || "Checking…" }}</p>
    <p v-else-if="busy === 'connect'" class="notice" role="status">
      Finish signing in to GitHub in the Git Credential Manager window. OdooDeck never sees your token.
    </p>

    <div v-if="problem && !busy" class="error" role="alert">
      <strong>{{ problem.title }}</strong>
      <pre v-if="problem.detail" class="mono">{{ problem.detail }}</pre>
      <DButton v-if="problem.code === 'GIT_AUTH_REQUIRED'" size="sm" @click="connect"><Lock :size="13" />Connect Enterprise</DButton>
      <DiagnosticsButton />
    </div>

    <section aria-label="Installed" class="block">
      <div class="block-head"><h2>Installed</h2><span class="sub">{{ versions.data.value?.length ?? "" }}</span></div>
      <p v-if="versions.isError.value" class="error">{{ versions.error.value?.message }}</p>
      <p v-else-if="versions.data.value && !versions.data.value.length" class="empty">
        None yet. <RouterLink to="/import">Import a workspace</RouterLink> with Odoo sources, or download one below.
      </p>
      <div v-else-if="versions.data.value" class="table" role="table">
        <div class="tr th" role="row">
          <span role="columnheader">Version</span><span role="columnheader">Location</span><span role="columnheader">Python</span>
          <span role="columnheader">Projects</span><span role="columnheader">Status</span><span />
        </div>
        <div v-for="v in versions.data.value" :key="v.id" class="tr" role="row">
          <span class="version">
            <strong>{{ v.version }}</strong>
            <span class="pill" :class="{ ent: v.edition === 'enterprise' }">{{ v.edition === "enterprise" ? "Enterprise" : "Community" }}</span>
          </span>
          <span class="mono path" :title="v.trees.map((t) => t.path).join('\n')">{{ v.trees.map((t) => t.path).join(" · ") }}</span>
          <span>{{ v.python }}</span>
          <span :class="{ muted: !v.projects }">{{ v.projects || "—" }}</span>
          <span class="status" :class="status(v).tone" :title="v.trees.find((t) => t.error)?.error ?? undefined">
            <span class="dot" />{{ busy === `update:${v.version}` ? "Updating…" : status(v).text }}
          </span>
          <span class="act">
            <DButton v-if="status(v).behind" size="sm" :disabled="busy !== null" @click="update(v)">Update</DButton>
          </span>
        </div>
      </div>
    </section>

    <section ref="available" aria-label="Available to install" class="block">
      <div class="block-head"><h2>Available to install</h2><span class="sub">from github.com/odoo</span></div>
      <div v-if="remote.isError.value" class="error" role="alert">
        <span>{{ remote.error.value?.message }}</span>
        <DButton size="sm" @click="remote.refetch()">Try again</DButton>
        <DiagnosticsButton />
      </div>
      <p v-else-if="remote.isLoading.value" class="empty">Asking GitHub…</p>
      <template v-else>
        <p v-if="!cards.length" class="empty">Every series from 16.0 on is installed.</p>
        <div v-else class="cards">
          <div v-for="c in cards" :key="`${c.version}-${c.edition}`" class="card">
            <div class="grow">
              <div class="card-title">{{ c.title }}</div>
              <div class="sub">{{ c.sub }}</div>
            </div>
            <DButton size="sm" :disabled="busy !== null" @click="download(c)">Download</DButton>
          </div>
        </div>
        <p class="root sub">
          <FolderOpen :size="14" />
          <span v-if="root" class="grow">Downloads go to <span class="mono">{{ root }}</span>, in odoo\&lt;version&gt; and enterprise\&lt;version&gt;.</span>
          <span v-else class="grow">Pick a folder for downloads; your first download asks for one.</span>
          <button type="button" class="link" :disabled="busy !== null" @click="chooseRoot">{{ root ? "Change" : "Choose folder" }}</button>
        </p>
        <p v-if="enterpriseAccess === 'auth_required'" class="root sub">
          <Lock :size="14" />Enterprise series show here once your GitHub account with Enterprise access is connected.
        </p>
        <p v-else-if="enterpriseAccess === 'error'" class="root sub">
          <Info :size="14" />Enterprise could not be checked: {{ remote.data.value?.enterprise_error }}
        </p>
      </template>
      <p class="root sub">
        <Info :size="14" />Enterprise downloads use your GitHub access through Git Credential Manager. OdooDeck never stores your token.
      </p>
    </section>
  </div>
</template>

<style scoped>
.screen {
  display: flex;
  flex-direction: column;
  gap: 18px;
  height: 100%;
  padding: 22px 28px;
  overflow: auto;
}
.head {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}
.grow {
  flex: 1;
  min-width: 0;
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
  font-size: 12px;
  color: var(--text-muted);
}
.progress {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 14px 16px;
  border: 1px solid var(--accent-border);
  border-radius: 10px;
  background: var(--accent-subtle);
}
.progress-icon {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: var(--accent-soft);
  color: var(--accent);
}
.bar {
  height: 6px;
  margin-top: 8px;
  border-radius: 3px;
  background: var(--accent-track);
  overflow: hidden;
}
.fill {
  height: 6px;
  border-radius: 3px;
  background: var(--accent);
  transition: width 0.3s;
}
.pct {
  font-size: 12px;
  font-weight: 500;
  color: var(--accent-text);
}
.notice {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--accent-subtle);
  color: var(--accent-text);
}
.error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
  user-select: text;
}
.error pre {
  margin: 0;
  font-size: 11.5px;
  white-space: pre-wrap;
  color: var(--text-2);
}
.block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.block-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.block-head .sub {
  margin: 0;
}
.empty {
  margin: 0;
  color: var(--text-muted);
}
.table {
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}
.tr {
  display: grid;
  grid-template-columns: 170px minmax(0, 1fr) 70px 70px 190px 90px;
  align-items: center;
  gap: 8px;
  min-height: 48px;
  padding: 0 16px;
  border-bottom: 1px solid var(--border);
}
.tr:last-child {
  border-bottom: 0;
}
.th {
  min-height: 32px;
  background: var(--bg-chrome);
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-muted);
}
.version {
  display: flex;
  align-items: center;
  gap: 8px;
}
.pill {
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
.pill.ent {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--text-2);
  user-select: text;
}
.muted {
  color: var(--text-muted);
}
.status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 4px;
  background: var(--text-muted);
}
.status.ok {
  color: var(--ok-text);
}
.status.ok .dot {
  background: var(--ok);
}
.status.warn {
  color: var(--warn-text);
}
.status.warn .dot {
  background: var(--warn);
}
.status.err {
  color: var(--err-text);
}
.status.err .dot {
  background: var(--err);
}
.status.muted {
  color: var(--text-muted);
}
.act {
  text-align: right;
}
.cards {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 10px;
}
.card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
}
.card-title {
  font-weight: 600;
}
.root {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 2px 0 0;
}
.root .mono {
  word-break: break-all;
}
.link {
  flex: none;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  color: var(--accent-text);
  cursor: pointer;
}
</style>
