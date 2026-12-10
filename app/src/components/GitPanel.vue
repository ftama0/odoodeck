<script setup lang="ts">
// Project Git tab: each addon repository with its branch, ahead/behind as of the last fetch, and local changes.
// Fetch runs on demand and every 15 minutes while the tab is open (spec: Git).
import { useQueryClient } from "@tanstack/vue-query";
import { revealItemInDir } from "@tauri-apps/plugin-opener";
import { ArrowDown, FolderOpen, GitBranch, RotateCw } from "lucide-vue-next";
import { computed, onMounted, onUnmounted, ref, toRef } from "vue";
import type { components } from "../api/schema";
import { requireApi } from "../core";
import { formatWhen } from "../format";
import { asProblem, type Problem } from "../jobs";
import { useProjectGit } from "../queries";
import DButton from "./ui/DButton.vue";
import DiagnosticsButton from "./DiagnosticsButton.vue";

type RepoStatus = components["schemas"]["RepoStatus"];
type ProjectGit = components["schemas"]["ProjectGitOut"];

const props = defineProps<{ projectId: number }>();
const id = toRef(props, "projectId");
const git = useProjectGit(id);
const queryClient = useQueryClient();

const busy = ref<string | null>(null);
const problem = ref<(Problem & { repo: string }) | null>(null);
const fetchedAt = ref<string | null>(null);
const FIFTEEN_MINUTES = 15 * 60_000;
let timer: number | undefined;

const repos = computed(() => git.data.value?.repos ?? []);

function store(next: RepoStatus) {
  queryClient.setQueryData<ProjectGit>(["git", id], (old) =>
    old ? { ...old, repos: old.repos.map((r) => (r.name === next.name ? next : r)) } : old,
  );
}

type Action = "fetch" | "pull" | "switch";

async function act(action: Action, repo: RepoStatus, branch?: string): Promise<boolean> {
  busy.value = `${action}:${repo.name}`;
  if (problem.value?.repo === repo.name) problem.value = null;
  const params = { path: { project_id: id.value, repo: repo.name } };
  try {
    const api = requireApi();
    const { data, error } =
      action === "fetch"
        ? await api.POST("/api/v1/projects/{project_id}/git/{repo}/fetch", { params })
        : action === "pull"
          ? await api.POST("/api/v1/projects/{project_id}/git/{repo}/pull", { params })
          : await api.POST("/api/v1/projects/{project_id}/git/{repo}/switch", { params, body: { branch: branch ?? "" } });
    if (error || !data) {
      problem.value = { ...asProblem(error, `git ${action} failed`), repo: repo.name };
      if (action === "switch") void git.refetch(); // put the branch picker back
      return false;
    }
    store(data);
    return true;
  } catch (e) {
    problem.value = { ...asProblem(e, `git ${action} failed`), repo: repo.name };
    return false;
  } finally {
    busy.value = null;
  }
}

async function fetchAll() {
  for (const repo of repos.value) await act("fetch", repo);
  fetchedAt.value = new Date().toISOString();
}

function onSwitch(repo: RepoStatus, event: Event) {
  const branch = (event.target as HTMLSelectElement).value;
  if (branch && branch !== repo.branch) void act("switch", repo, branch);
}

function sync(r: RepoStatus): { text: string; tone: "ok" | "warn" | "info" | "muted" } {
  if (!r.upstream) return { text: r.branch ? "No upstream" : "Detached", tone: "muted" };
  if (r.behind && r.ahead) return { text: `${r.ahead} ahead, ${r.behind} behind`, tone: "warn" };
  if (r.behind) return { text: `${r.behind} behind`, tone: "warn" };
  if (r.ahead) return { text: `${r.ahead} ahead`, tone: "info" };
  return { text: "In sync", tone: "ok" };
}

function local(r: RepoStatus): string {
  const parts = [];
  if (r.conflicts) parts.push(`${r.conflicts} conflicted`);
  if (r.changed) parts.push(`${r.changed} changed`);
  if (r.untracked) parts.push(`${r.untracked} untracked`);
  return parts.join(", ") || "Clean";
}

onMounted(() => {
  timer = window.setInterval(() => {
    if (!busy.value) void fetchAll();
  }, FIFTEEN_MINUTES);
});
onUnmounted(() => window.clearInterval(timer));
</script>

<template>
  <section class="git" aria-label="Addon repositories">
    <div class="head">
      <div class="grow">
        <h2>Addon repositories</h2>
        <p class="sub">
          Ahead and behind as of the last fetch<template v-if="fetchedAt"> · fetched {{ formatWhen(fetchedAt) }}</template>.
          Pull only fast-forwards; it never merges.
        </p>
      </div>
      <DButton :disabled="busy !== null || !repos.length" @click="fetchAll"><RotateCw :size="14" />Fetch all</DButton>
    </div>

    <p v-if="git.isError.value" class="error">{{ git.error.value?.message }}</p>
    <p v-else-if="git.isLoading.value" class="sub">Reading repositories…</p>
    <p v-else-if="!repos.length" class="sub">No addon folder of this project is in a git repository.</p>

    <div v-if="repos.length" class="table" role="table">
      <div class="tr th" role="row">
        <span role="columnheader">Repository</span><span role="columnheader">Branch</span>
        <span role="columnheader">Remote</span><span role="columnheader">Local</span>
        <span role="columnheader">Last commit</span><span />
      </div>
      <template v-for="r in repos" :key="r.name">
        <div class="tr" role="row">
          <span class="name">
            <GitBranch :size="14" class="muted" />
            <span class="ellipsis" :title="r.path">{{ r.name }}</span>
            <button type="button" class="icon" aria-label="Show in Explorer" title="Show in Explorer" @click="revealItemInDir(r.path)">
              <FolderOpen :size="13" />
            </button>
          </span>
          <span>
            <select
              class="select mono"
              :value="r.branch ?? ''"
              :aria-label="`Branch of ${r.name}`"
              :disabled="busy !== null"
              @change="onSwitch(r, $event)"
            >
              <option v-if="!r.branch" value="">detached {{ (r.head ?? "").slice(0, 8) }}</option>
              <option v-for="b in r.branches" :key="b" :value="b">{{ b }}</option>
            </select>
          </span>
          <span class="sync" :class="sync(r).tone" :title="r.upstream ?? undefined">
            {{ busy === `fetch:${r.name}` ? "Fetching…" : busy === `pull:${r.name}` ? "Pulling…" : sync(r).text }}
          </span>
          <span :class="{ muted: local(r) === 'Clean', warn: r.conflicts }">{{ local(r) }}</span>
          <span class="ellipsis commit" :title="r.last_commit ?? undefined">
            {{ r.last_commit ?? "No commits" }}
            <span v-if="r.last_commit_at" class="muted"> · {{ formatWhen(r.last_commit_at) }}</span>
          </span>
          <span class="act">
            <DButton size="sm" variant="ghost" :disabled="busy !== null" @click="act('fetch', r)">Fetch</DButton>
            <DButton size="sm" :disabled="busy !== null || !r.behind" @click="act('pull', r)"><ArrowDown :size="13" />Pull</DButton>
          </span>
        </div>
        <div v-if="problem && problem.repo === r.name" class="problem" role="alert">
          <strong>{{ problem.title }}</strong>
          <pre v-if="problem.detail" class="mono">{{ problem.detail }}</pre>
          <DiagnosticsButton />
        </div>
      </template>
    </div>

    <div v-if="git.data.value?.not_git.length" class="not-git">
      <span class="sub">Not in git:</span>
      <span v-for="f in git.data.value.not_git" :key="f" class="mono sub">{{ f }}</span>
    </div>
  </section>
</template>

<style scoped>
.git {
  display: flex;
  flex-direction: column;
  gap: 12px;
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
.table {
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
}
.tr {
  display: grid;
  grid-template-columns: minmax(140px, 1.2fr) 170px 130px 140px minmax(0, 1.6fr) 150px;
  align-items: center;
  gap: 10px;
  min-height: 46px;
  padding: 0 14px;
  border-bottom: 1px solid var(--border);
}
.tr:last-child,
.problem:last-child {
  border-bottom: 0;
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
  align-items: center;
  gap: 7px;
  min-width: 0;
  font-weight: 600;
}
.ellipsis {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.commit {
  font-size: 12.5px;
}
.muted {
  color: var(--text-muted);
}
.warn {
  color: var(--warn-text);
}
.icon {
  display: inline-flex;
  flex: none;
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
.select {
  width: 100%;
  height: 28px;
  padding: 0 6px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--bg);
  font-size: 12px;
  color: var(--text);
}
.sync.ok {
  color: var(--ok-text);
}
.sync.warn {
  color: var(--warn-text);
}
.sync.info {
  color: var(--accent-text);
}
.sync.muted {
  color: var(--text-muted);
}
.act {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
}
.problem {
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--err-bg);
  color: var(--err-text);
  user-select: text;
}
.problem pre {
  margin: 6px 0 0;
  font-size: 11.5px;
  white-space: pre-wrap;
  color: var(--text-2);
}
.error {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius);
  background: var(--err-bg);
  color: var(--err-text);
}
.not-git {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
}
.not-git .sub {
  margin: 0;
}
</style>
