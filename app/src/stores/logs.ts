// Log entries per project, fed by GET /logs and `instance.log` events (spec: GUI, State).
import { defineStore } from "pinia";
import { ref } from "vue";
import type { components } from "../api/schema";
import { requireApi } from "../core";

export type LogEntry = components["schemas"]["LogEntryOut"];
export type LevelFilter = "all" | "warning" | "error";

/** Entries kept in memory per project; the core keeps the same number. */
export const LOG_CAP = 10_000;

const SEVERE = new Set(["ERROR", "CRITICAL"]);
const WARNED = new Set(["WARNING", "ERROR", "CRITICAL"]);

export function isError(entry: LogEntry): boolean {
  return SEVERE.has(entry.level);
}

export const useLogs = defineStore("logs", () => {
  // Plain arrays outside Vue's reactivity (10,000 deep proxies are slow); `version` tells readers to re-read.
  const lists = new Map<number, LogEntry[]>();
  const states = new Map<number, string>();
  const loaded = new Set<number>();
  const version = ref(0);

  // UI state for the dock.
  const dockOpen = ref(true);
  const level = ref<LevelFilter>("all");
  const query = ref("");

  function entries(projectId: number): readonly LogEntry[] {
    void version.value;
    return lists.get(projectId) ?? [];
  }

  function filtered(projectId: number): LogEntry[] {
    const needle = query.value.trim().toLowerCase();
    const keep = level.value === "all" ? null : level.value === "warning" ? WARNED : SEVERE;
    return entries(projectId).filter(
      (e) =>
        (!keep || keep.has(e.level)) &&
        (!needle || e.message.toLowerCase().includes(needle) || (e.logger ?? "").toLowerCase().includes(needle)),
    );
  }

  function errorCount(projectId: number): number {
    return entries(projectId).filter(isError).length;
  }

  /** Adds new entries and replaces ones that grew (a traceback arrives after its head line). */
  function upsert(projectId: number, incoming: LogEntry[]) {
    let list = lists.get(projectId) ?? [];
    for (const entry of incoming) {
      const last = list[list.length - 1];
      if (!last || entry.seq > last.seq) {
        list.push(entry);
        continue;
      }
      for (let i = list.length - 1; i >= 0 && list[i].seq >= entry.seq; i--) {
        if (list[i].seq === entry.seq) {
          list[i] = entry;
          break;
        }
      }
    }
    if (list.length > LOG_CAP) list = list.slice(list.length - LOG_CAP);
    lists.set(projectId, list);
    version.value++;
  }

  /** A fresh start numbers its entries from 1 again, so the previous run's log is dropped. */
  function onState(projectId: number, state: string) {
    const previous = states.get(projectId);
    states.set(projectId, state);
    if (state === "starting" && previous !== "starting" && lists.has(projectId)) {
      lists.set(projectId, []);
      version.value++;
    }
  }

  /** Reads what the core buffered before this window was listening. */
  async function load(projectId: number) {
    if (loaded.has(projectId)) return;
    loaded.add(projectId);
    const list = lists.get(projectId) ?? [];
    const since = list.length ? list[list.length - 1].seq : 0;
    const { data } = await requireApi().GET("/api/v1/projects/{project_id}/logs", {
      params: { path: { project_id: projectId }, query: { since } },
    });
    if (data) upsert(projectId, data);
    else loaded.delete(projectId);
  }

  return { dockOpen, level, query, entries, filtered, errorCount, upsert, onState, load };
});
