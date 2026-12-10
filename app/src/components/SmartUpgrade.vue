<script setup lang="ts">
// Smart upgrade dialog (mockup: SmartUpgrade): the plan, a per-module override, then the upgrade job.
import { revealItemInDir } from "@tauri-apps/plugin-opener";
import { AlertTriangle, CheckCircle2, X } from "lucide-vue-next";
import { computed, nextTick, ref, watch } from "vue";
import type { components } from "../api/schema";
import { requireApi } from "../core";
import { useJobRunner } from "../jobs";
import { useUpgradePlan } from "../queries";
import DButton from "./ui/DButton.vue";
import DiagnosticsButton from "./DiagnosticsButton.vue";
import DToggle from "./ui/DToggle.vue";

type Action = components["schemas"]["ModulePlan"]["action"];
type UpgradeOut = components["schemas"]["UpgradeOut"];

const props = defineProps<{ projectId: number; projectName: string }>();
const open = defineModel<boolean>({ required: true });

const ACTIONS: { id: Action; label: string }[] = [
  { id: "upgrade", label: "Upgrade" },
  { id: "restart", label: "Restart" },
  { id: "refresh", label: "Refresh" },
  { id: "nothing", label: "Nothing" },
];

const dialog = ref<HTMLDialogElement | null>(null);
const id = computed(() => props.projectId);
const plan = useUpgradePlan(id, open);
const job = useJobRunner<"upgrade" | "rollback">();

const include = ref<Record<string, boolean>>({});
const chosen = ref<Record<string, Action>>({});
const snapshot = ref(true);
const test = ref(false);
const result = ref<UpgradeOut | null>(null);
const rolledBack = ref(false);
const copied = ref(false);

const modules = computed(() => plan.data.value?.modules ?? []);
const database = computed(() => plan.data.value?.database ?? "");

function reset() {
  include.value = Object.fromEntries(modules.value.map((m) => [m.name, m.action !== "nothing"]));
  chosen.value = Object.fromEntries(modules.value.map((m) => [m.name, m.action]));
  result.value = null;
  rolledBack.value = false;
  job.problem.value = null;
}

watch(open, async (value) => {
  if (value) {
    reset();
    await nextTick();
    dialog.value?.showModal();
  } else dialog.value?.close();
});
// A fresh plan (a file changed while the dialog is open) resets the choices, unless a run is under way.
watch(modules, () => {
  if (!job.busy.value && !result.value && !job.problem.value) reset();
});

function picked(action: Action): string[] {
  return modules.value.filter((m) => include.value[m.name] && chosen.value[m.name] === action).map((m) => m.name);
}
const upgrades = computed(() => picked("upgrade"));
const restarts = computed(() => picked("restart"));
const refreshes = computed(() => picked("refresh"));
const unchanged = computed(() => Math.max(0, (plan.data.value?.total_modules ?? 0) - modules.value.length));

const since = computed(() => {
  const repos = plan.data.value?.repos ?? [];
  if (repos.length === 0) return "no addon repositories in git";
  if (repos.every((r) => r.started_now)) return "tracking changes from now";
  if (repos.length > 1) return `changes since the last upgrade in ${repos.length} repositories`;
  const r = repos[0];
  const when = r.since ? `, ${new Date(r.since).toLocaleDateString(undefined, { day: "numeric", month: "short" })}` : "";
  return `changes since ${r.baseline?.slice(0, 7) ?? "?"} (last upgrade${when})`;
});

const command = computed(() => {
  const parts = ["odoo-bin -c odoo.conf -d", database.value, "-u", upgrades.value.join(","), "--stop-after-init"];
  return test.value ? [...parts, "--test-enable"].join(" ") : parts.join(" ");
});

const primary = computed(() => {
  if (upgrades.value.length) return snapshot.value ? "Snapshot & upgrade" : "Upgrade";
  if (restarts.value.length) return "Restart";
  return "Done";
});

function summary(m: components["schemas"]["ModulePlan"]): string {
  if (m.installed === false) return `Not installed in ${database.value}`;
  const reasons = [...new Set(m.files.filter((f) => f.action === m.action).map((f) => f.reason))];
  const files = m.files.filter((f) => f.path).length;
  const text = reasons.slice(0, 2).join(", ") + (reasons.length > 2 ? ", …" : "");
  return files ? `${text} · ${files} file${files === 1 ? "" : "s"}` : text;
}

async function copy() {
  await navigator.clipboard.writeText(command.value);
  copied.value = true;
  setTimeout(() => (copied.value = false), 1500);
}

async function runUpgrade() {
  const body = {
    modules: modules.value.filter((m) => include.value[m.name]).map((m) => ({ name: m.name, action: chosen.value[m.name] })),
    snapshot: snapshot.value,
    test: test.value,
  };
  const done = await job.run(
    "upgrade",
    () => requireApi().POST("/api/v1/projects/{project_id}/upgrade", { params: { path: { project_id: id.value } }, body }),
    "The upgrade failed",
  );
  if (!done) return;
  const { data } = await requireApi().GET("/api/v1/jobs/{job_id}/upgrade", { params: { path: { job_id: done.id } } });
  result.value = data ?? null;
}

const failure = computed(() => job.problem.value);
const failedSnapshot = computed(() => {
  const value = failure.value?.data?.snapshot_id;
  return typeof value === "number" ? value : null;
});
const failedTail = computed(() => {
  const value = failure.value?.data?.tail;
  return Array.isArray(value) ? value.join("\n") : (failure.value?.detail ?? "");
});
const failedLog = computed(() => {
  const value = failure.value?.data?.log_path;
  return typeof value === "string" ? value : null;
});

async function rollback() {
  const snap = failedSnapshot.value;
  if (snap === null) return;
  const name = database.value;
  const problem = failure.value;
  const done = await job.run(
    "rollback",
    () =>
      requireApi().POST("/api/v1/databases/{name}/snapshots/{snapshot_id}/rollback", {
        // The user asked for this roll back of the failed run's own snapshot; the failed state is not worth keeping.
        params: { path: { name, snapshot_id: snap }, query: { confirm: name, snapshot: false } },
      }),
    "The roll back failed",
  );
  if (done) {
    rolledBack.value = true;
    job.problem.value = problem; // keep the log in view
  }
}

function onCancel(event: Event) {
  if (job.busy.value) event.preventDefault();
  else open.value = false;
}
</script>

<template>
  <dialog ref="dialog" class="dialog" aria-labelledby="su-title" @cancel="onCancel">
    <div class="head">
      <div class="grow">
        <h2 id="su-title">Smart upgrade</h2>
        <p class="sub">
          {{ projectName }}<template v-if="database"> · database {{ database }} · {{ since }}</template>
        </p>
      </div>
      <button type="button" class="close" aria-label="Close" :disabled="!!job.busy.value" @click="open = false">
        <X :size="16" />
      </button>
    </div>

    <p v-if="plan.isPending.value" class="body sub">Comparing with the last upgrade…</p>
    <div v-else-if="plan.isError.value" class="body">
      <div class="banner banner--err"><AlertTriangle :size="16" /><span>{{ plan.error.value?.message }}</span></div>
    </div>

    <template v-else-if="result">
      <div class="body done">
        <CheckCircle2 :size="18" class="ok" />
        <div class="grow">
          <strong v-if="result.upgraded.length">Upgraded {{ result.upgraded.join(", ") }}.</strong>
          <strong v-else-if="result.restarted">Restarted Odoo.</strong>
          <strong v-else>Nothing to run.</strong>
          <p v-if="result.upgraded.length && !result.started" class="sub">Odoo was stopped, so it stays stopped.</p>
          <p v-if="result.refresh.length" class="sub">
            Web assets changed in {{ result.refresh.join(", ") }}: hard-refresh the browser (Ctrl F5).
          </p>
          <p v-if="result.left_out.length" class="sub">
            {{ result.left_out.join(", ") }} {{ result.left_out.length === 1 ? "stays" : "stay" }} in the next plan.
          </p>
        </div>
      </div>
      <div class="foot">
        <span class="grow" />
        <DButton variant="primary" @click="open = false">Close</DButton>
      </div>
    </template>

    <template v-else-if="failure && !job.busy.value">
      <div class="body">
        <div class="banner banner--err" role="alert">
          <AlertTriangle :size="16" />
          <div class="grow">
            <strong>{{ failure.title }}</strong>
            <span v-if="rolledBack" class="sub">{{ database }} is back as it was before the upgrade.</span>
            <span v-else-if="failedSnapshot !== null" class="sub">Odoo is stopped. Roll back to the snapshot, or fix the module and run again.</span>
            <span v-else-if="failure.data" class="sub">Odoo is stopped. Fix the module and run the upgrade again.</span>
          </div>
          <DiagnosticsButton />
        </div>
        <pre v-if="failedTail" class="log">{{ failedTail }}</pre>
      </div>
      <div class="foot">
        <span class="grow" />
        <DButton v-if="failedLog" variant="ghost" @click="revealItemInDir(failedLog)">Show log</DButton>
        <DButton variant="secondary" @click="reset">Back to plan</DButton>
        <DButton v-if="failedSnapshot !== null && !rolledBack" variant="primary" @click="rollback">Roll back to snapshot</DButton>
      </div>
    </template>

    <template v-else>
      <p v-if="!modules.length" class="body sub">No module changed since the last upgrade of {{ database }}.</p>
      <template v-else>
        <div class="chips">
          <span v-if="upgrades.length" class="chip chip--accent">{{ upgrades.length }} upgrade</span>
          <span v-if="restarts.length" class="chip">{{ restarts.length }} restart</span>
          <span v-if="refreshes.length" class="chip chip--ok">{{ refreshes.length }} asset refresh</span>
          <span class="chip chip--plain">{{ unchanged }} unchanged</span>
        </div>
        <ul class="modules" aria-label="Modules">
          <li v-for="m in modules" :key="m.path" :class="{ off: !include[m.name] }">
            <input v-model="include[m.name]" type="checkbox" :aria-label="`Include ${m.name}`" :disabled="!!job.busy.value" />
            <div class="grow">
              <div class="mod">{{ m.name }}</div>
              <div class="why" :title="m.files.map((f) => `${f.path}: ${f.reason}`).join('\n')">{{ summary(m) }}</div>
            </div>
            <select
              v-model="chosen[m.name]"
              class="action"
              :class="`action--${chosen[m.name]}`"
              :aria-label="`Action for ${m.name}`"
              :disabled="!include[m.name] || !!job.busy.value"
            >
              <option v-for="a in ACTIONS" :key="a.id" :value="a.id">{{ a.label }}</option>
            </select>
          </li>
        </ul>
        <div class="options">
          <template v-if="upgrades.length">
            <DToggle v-model="snapshot" :label="`Snapshot ${database} first`" hint="roll back in one click if anything fails" />
            <DToggle v-model="test" label="Run tests for upgraded modules" hint="adds --test-enable" />
            <div class="command">
              <span class="cmd" :title="command">{{ command }}</span>
              <button type="button" class="copy" @click="copy">{{ copied ? "Copied" : "Copy" }}</button>
            </div>
          </template>
          <p v-else-if="restarts.length" class="sub">No upgrade needed: Odoo restarts once if it is running.</p>
          <p v-else-if="refreshes.length" class="sub">Only web assets changed: hard-refresh the browser (Ctrl F5).</p>
        </div>
      </template>
      <div class="foot">
        <span v-if="job.busy.value" class="grow progress">
          <span class="bar"><span :style="{ width: `${Math.round(job.fraction.value * 100)}%` }" /></span>
          <span class="msg">{{ job.progress.value || "Starting" }}</span>
        </span>
        <span v-else class="grow sub">
          <template v-if="upgrades.length">
            {{ upgrades.length }} of {{ plan.data.value?.total_modules ?? "?" }} modules upgraded instead of -u all
          </template>
        </span>
        <DButton variant="secondary" :disabled="!!job.busy.value" @click="open = false">Cancel</DButton>
        <DButton v-if="modules.length" variant="primary" :disabled="!!job.busy.value" @click="runUpgrade">{{ primary }}</DButton>
      </div>
    </template>
  </dialog>
</template>

<style scoped>
.dialog {
  width: 780px;
  max-width: calc(100vw - 48px);
  max-height: calc(100vh - 96px);
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--bg);
  color: var(--text);
  box-shadow: var(--shadow-dialog);
  overflow: auto;
}
.dialog::backdrop {
  background: rgba(24, 24, 27, 0.32);
}
.head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 18px 20px 14px;
}
h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 600;
  letter-spacing: -0.2px;
}
.sub {
  margin: 4px 0 0;
  color: var(--text-muted);
}
.grow {
  flex: 1;
  min-width: 0;
}
.close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 0;
  border-radius: 7px;
  background: none;
  color: var(--text-2);
  cursor: pointer;
}
.close:hover {
  background: var(--bg-hover);
}
.body {
  padding: 0 20px 16px;
}
.done {
  display: flex;
  gap: 10px;
}
.ok {
  color: var(--ok);
  flex: none;
}
.chips {
  display: flex;
  gap: 8px;
  padding: 0 20px 14px;
}
.chip {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border-radius: 12px;
  background: var(--bg-hover);
  color: var(--text-2);
  font-size: 12px;
  font-weight: 600;
}
.chip--accent {
  background: var(--accent-soft);
  color: var(--accent-text);
}
.chip--ok {
  background: var(--ok-bg);
  color: var(--ok-text);
}
.chip--plain {
  background: none;
  color: var(--text-muted);
  font-weight: 400;
}
.modules {
  margin: 0 20px;
  padding: 0;
  list-style: none;
  border: 1px solid var(--border);
  border-radius: 10px;
  max-height: 320px;
  overflow: auto;
}
.modules li {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--divider);
}
.modules li:last-child {
  border-bottom: 0;
}
.modules li.off .mod,
.modules li.off .why {
  opacity: 0.55;
}
.modules input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--accent);
}
.mod {
  font-weight: 600;
}
.why {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.action {
  height: 28px;
  padding: 0 6px 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--bg);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-2);
}
.action--upgrade {
  border-color: var(--accent-border);
  background: var(--accent-subtle);
  color: var(--accent-text);
}
.action--refresh {
  border-color: var(--ok-bg);
  background: var(--ok-bg);
  color: var(--ok-text);
}
.options {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px;
}
.options .sub {
  margin: 0;
}
.command {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-subtle);
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-2);
}
.cmd {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.copy {
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--border-strong);
  border-radius: 6px;
  background: var(--bg);
  font-family: var(--font-sans);
  font-size: 11.5px;
  color: var(--text-2);
  cursor: pointer;
}
.foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px 20px;
  border-top: 1px solid var(--divider);
  background: var(--bg-subtle);
}
.foot .sub {
  margin: 0;
  font-size: 12px;
}
.progress {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--text-2);
}
.bar {
  flex: none;
  width: 120px;
  height: 4px;
  border-radius: 2px;
  background: var(--border);
  overflow: hidden;
}
.bar span {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.2s;
}
.msg {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.banner {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--radius-lg);
}
.banner--err {
  border: 1px solid var(--err-bg);
  background: var(--err-bg);
  color: var(--err-text);
}
.banner .grow {
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--text);
}
.banner .sub {
  margin: 0;
}
.log {
  max-height: 260px;
  margin: 12px 0 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg-subtle);
  font-family: var(--font-mono);
  font-size: 11.5px;
  white-space: pre-wrap;
  word-break: break-all;
  overflow: auto;
}
</style>
