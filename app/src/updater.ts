// App updates (spec: Release): a signed manifest on the latest GitHub Release. OdooDeck asks before installing
// and never installs while an upgrade or a restore is running, because the update restarts the core and stops
// every instance with it.
import { ask } from "@tauri-apps/plugin-dialog";
import { relaunch } from "@tauri-apps/plugin-process";
import { check, type Update } from "@tauri-apps/plugin-updater";
import { computed, ref, shallowRef } from "vue";
import { activeJobs } from "./live";

const CHECK_EVERY = 6 * 60 * 60 * 1000;
const BLOCKING: Record<string, string> = { "project.upgrade": "an upgrade", "db.restore": "a restore" };

// shallowRef, not ref: Update keeps its resource id in a private class field, which a reactive Proxy cannot
// read, so downloadAndInstall() on a deep ref fails with "Cannot read private member".
export const available = shallowRef<Update | null>(null);
export const installing = ref(false);
export const updateError = ref<string | null>(null);

/** What must finish before an update may install, if anything. */
export const blockedBy = computed(() => {
  for (const kind of activeJobs.values()) if (BLOCKING[kind]) return BLOCKING[kind];
  return null;
});

export async function checkForUpdate(): Promise<void> {
  try {
    available.value = await check();
  } catch {
    // Offline, or no release published yet: nothing to offer, and nothing worth an alert.
  }
}

export async function installUpdate(): Promise<void> {
  const update = available.value;
  if (!update || installing.value) return;
  if (blockedBy.value) {
    updateError.value = `Wait until ${blockedBy.value} has finished.`;
    return;
  }
  const yes = await ask(
    `Install OdooDeck ${update.version} now? OdooDeck restarts, and running Odoo instances stop.`,
    { title: "Update OdooDeck", kind: "info", okLabel: "Install and restart", cancelLabel: "Not now" },
  );
  if (!yes || blockedBy.value) return;
  installing.value = true;
  updateError.value = null;
  try {
    await update.downloadAndInstall();
    await relaunch();
  } catch (e) {
    updateError.value = e instanceof Error ? e.message : String(e);
  } finally {
    installing.value = false;
  }
}

/** Check now and every few hours. Development builds never check. */
export function watchForUpdates(): void {
  if (import.meta.env.DEV) return;
  void checkForUpdate();
  setInterval(() => void checkForUpdate(), CHECK_EVERY);
}
