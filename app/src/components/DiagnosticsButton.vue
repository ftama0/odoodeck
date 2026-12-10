<script setup lang="ts">
// Copy diagnostics: asks where to save, then the core zips versions, health, settings and log tails (secrets redacted).
import { downloadDir, join } from "@tauri-apps/api/path";
import { save } from "@tauri-apps/plugin-dialog";
import { revealItemInDir } from "@tauri-apps/plugin-opener";
import { FileArchive, FolderOpen } from "lucide-vue-next";
import { ref } from "vue";
import { requireApi } from "../core";
import { problemMessage } from "../queries";
import DButton from "./ui/DButton.vue";

withDefaults(defineProps<{ variant?: "secondary" | "ghost" }>(), { variant: "ghost" });

const busy = ref(false);
const savedPath = ref<string | null>(null);
const error = ref<string | null>(null);

function fileName(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `odoodeck-diagnostics-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.zip`;
}

async function defaultPath(): Promise<string> {
  try {
    return await join(await downloadDir(), fileName());
  } catch {
    return fileName();
  }
}

async function copy() {
  error.value = null;
  const path = await save({ defaultPath: await defaultPath(), filters: [{ name: "Zip", extensions: ["zip"] }] });
  if (!path) return;
  busy.value = true;
  try {
    const { data, error: problem } = await requireApi().POST("/api/v1/diagnostics", { body: { path } });
    if (problem || !data) error.value = problemMessage(problem, "The diagnostics zip was not saved");
    else savedPath.value = data.path;
  } catch (e) {
    error.value = problemMessage(e, "The diagnostics zip was not saved");
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <span class="diag">
    <DButton size="sm" :variant="variant" :disabled="busy" title="Save a zip of versions, health checks and recent logs to attach to a bug report. Passwords and tokens are left out." @click="copy">
      <FileArchive :size="13" />{{ busy ? "Collecting…" : "Copy diagnostics" }}
    </DButton>
    <DButton v-if="savedPath && !busy" size="sm" variant="ghost" title="Show the diagnostics zip in Explorer" @click="revealItemInDir(savedPath)">
      <FolderOpen :size="13" />Saved. Show in Explorer
    </DButton>
    <span v-if="error" class="err">{{ error }}</span>
  </span>
</template>

<style scoped>
.diag {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.err {
  font-size: 12px;
}
</style>
