<script setup lang="ts">
import { open } from "@tauri-apps/plugin-dialog";
import { Check, Copy, Download, ExternalLink, FolderOpen, RefreshCw, TerminalSquare } from "lucide-vue-next";
import { computed, reactive, ref } from "vue";
import type { components } from "../api/schema";
import DButton from "../components/ui/DButton.vue";
import ListRow from "../components/ui/ListRow.vue";
import StatusDot from "../components/ui/StatusDot.vue";
import { requireApi } from "../core";
import { waitForJob } from "../events";
import { problemMessage, useHealth } from "../queries";

type CheckOut = components["schemas"]["CheckOut"];
type FixState = { running: boolean; message?: string; error?: string; done?: string };

const health = useHealth();
const copied = ref<string | null>(null);
const steps = ref<string | null>(null);
const fixes = reactive<Record<string, FixState>>({});

const summary = computed(() => {
  const checks = health.data.value?.checks ?? [];
  const issues = checks.filter((c) => c.status !== "ok").length;
  return issues === 0 ? `All ${checks.length} checks pass` : `${issues} of ${checks.length} checks need attention`;
});

const anyRunning = computed(() => Object.values(fixes).some((f) => f.running));

function subtitle(check: CheckOut): string {
  const f = fixes[check.id];
  return f?.error ?? (f?.running ? f.message : f?.done) ?? check.detail;
}

async function copy(id: string, text: string) {
  await navigator.clipboard.writeText(text);
  copied.value = id;
  setTimeout(() => (copied.value = null), 1500);
}

async function runFix(check: CheckOut) {
  let path: string | undefined;
  if (check.fix?.action === "pick_folder") {
    const picked = await open({ directory: true, title: "Choose the PostgreSQL bin folder" });
    if (typeof picked !== "string") return;
    path = picked;
  }
  fixes[check.id] = { running: true, message: check.fix?.label };
  const state = fixes[check.id]; // the reactive proxy, so updates reach the row
  try {
    const { data, error } = await requireApi().POST("/api/v1/health/fix", { body: { check_id: check.id, path } });
    if (error || !data) throw error ?? new Error("The fix did not start");
    const job = await waitForJob(data.id, (j) => (state.message = j.message ?? state.message));
    if (job.state !== "done") throw new Error(job.error ?? "The fix did not finish");
    state.done = job.message ?? undefined;
    await health.refetch();
  } catch (e) {
    state.error = problemMessage(e, "The fix failed");
  } finally {
    state.running = false;
  }
}

const ACTION = {
  winget: { icon: Download, label: "Install" },
  pick_folder: { icon: FolderOpen, label: "Choose folder…" },
  open_services: { icon: ExternalLink, label: "Open Services" },
} as const;

function action(check: CheckOut) {
  const a = check.fix?.action;
  return a && a in ACTION ? ACTION[a as keyof typeof ACTION] : null;
}
</script>

<template>
  <div class="page">
    <header class="head">
      <div class="grow">
        <h1>Health</h1>
        <p v-if="health.data.value">{{ summary }}</p>
        <p v-else-if="health.isError.value">The core did not answer. {{ health.error.value?.message }}</p>
        <p v-else>Checking your machine…</p>
      </div>
      <DButton :disabled="health.isFetching.value || anyRunning" @click="health.refetch()">
        <RefreshCw :size="14" :class="{ spin: health.isFetching.value }" />Check again
      </DButton>
    </header>

    <div v-if="health.data.value" class="card">
      <template v-for="check in health.data.value.checks" :key="check.id">
        <ListRow
          :title="check.label"
          :subtitle="subtitle(check)"
          :tone="fixes[check.id]?.error ? 'error' : check.status === 'ok' ? 'default' : check.status"
        >
          <template #leading><StatusDot :status="check.status" /></template>
          <template v-if="check.fix && check.status !== 'ok'" #trailing>
            <div class="actions">
              <template v-if="action(check)">
                <DButton
                  v-if="check.fix.command"
                  size="sm"
                  variant="ghost"
                  :title="`Copy: ${check.fix.command}`"
                  @click="copy(check.id, check.fix.command)"
                >
                  <Check v-if="copied === check.id" :size="13" /><Copy v-else :size="13" />
                </DButton>
                <DButton
                  size="sm"
                  :variant="check.status === 'error' ? 'primary' : 'secondary'"
                  :disabled="anyRunning"
                  :title="check.fix.label"
                  @click="runFix(check)"
                >
                  <RefreshCw v-if="fixes[check.id]?.running" :size="13" class="spin" />
                  <component :is="action(check)!.icon" v-else :size="13" />
                  {{ fixes[check.id]?.running ? "Working…" : action(check)!.label }}
                </DButton>
              </template>
              <DButton
                v-else-if="check.fix.action === 'show_steps'"
                size="sm"
                @click="steps = steps === check.id ? null : check.id"
              >
                <TerminalSquare :size="13" />{{ steps === check.id ? "Hide steps" : "How to enable" }}
              </DButton>
              <span v-else class="fix">{{ check.fix.label }}</span>
            </div>
          </template>
        </ListRow>
        <div v-if="steps === check.id && check.fix?.command" class="steps">
          <p>Open PowerShell as administrator, run this, then restart OdooDeck:</p>
          <div class="cmd">
            <code>{{ check.fix.command }}</code>
            <DButton size="sm" @click="copy(`${check.id}-steps`, check.fix.command)">
              <Check v-if="copied === `${check.id}-steps`" :size="13" /><Copy v-else :size="13" />
              {{ copied === `${check.id}-steps` ? "Copied" : "Copy" }}
            </DButton>
          </div>
        </div>
      </template>
    </div>
    <p v-if="health.data.value?.checks.some((c) => c.fix?.action === 'winget' && c.status !== 'ok')" class="note">
      Install runs winget, which accepts the package's license for you. Windows may ask for administrator rights.
    </p>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 22px 28px;
}
.head {
  display: flex;
  align-items: flex-end;
  gap: 12px;
}
.grow {
  flex: 1;
}
h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.3px;
}
p {
  margin: 4px 0 0;
  color: var(--text-muted);
}
.card {
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
.fix {
  font-size: 12px;
  color: var(--text-muted);
}
.steps {
  padding: 10px 16px 14px 40px;
  border-bottom: 1px solid var(--divider);
  background: var(--surface-muted, #fafafa);
}
.steps p {
  margin: 0 0 8px;
  font-size: 12px;
}
.cmd {
  display: flex;
  align-items: center;
  gap: 10px;
}
.cmd code {
  flex: 1;
  font-size: 12px;
  user-select: text;
  word-break: break-all;
}
.note {
  font-size: 12px;
}
.spin {
  animation: spin 0.8s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
