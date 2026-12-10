// Tray menu: Rust draws it from the project list sent here, and sends Start and Stop clicks back.
import type { QueryClient } from "@tanstack/vue-query";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { requireApi } from "./core";
import { waitForJob } from "./events";
import type { ProjectOut } from "./live";
import { router } from "./router";
import { type IntentKind, useCommands } from "./stores/commands";

type TrayProject = { id: number; name: string; state: string; port: number | null };
type TrayAction = { action: "start" | "stop"; projectId: number };

/** Show the window on the project. `retry` lets the project screen run the action again with its own flow
 * (the .gitignore question, the problem banner), so nothing a tray click hit goes unseen. */
function showProject(id: number, retry?: IntentKind) {
  void invoke("show_window");
  if (retry) useCommands().request(retry, id);
  void router.push(`/projects/${id}`);
}

async function act({ action, projectId }: TrayAction) {
  const params = { params: { path: { project_id: projectId } } };
  try {
    if (action === "stop") {
      const { error } = await requireApi().POST("/api/v1/projects/{project_id}/stop", params);
      if (error) showProject(projectId, "stop");
      return;
    }
    const { data, error } = await requireApi().POST("/api/v1/projects/{project_id}/start", params);
    if (error || !data) return showProject(projectId, "start");
    // A failed start leaves the instance "failed" with its reason, which the project screen shows.
    const job = await waitForJob(data.id);
    if (job.state === "failed") showProject(projectId);
  } catch {
    showProject(projectId);
  }
}

export function connectTray(queryClient: QueryClient) {
  // The projects cache follows instance.state events (live.ts); the menu is rebuilt only when what it shows changes.
  let sent = "";
  function sync() {
    const items: TrayProject[] = (queryClient.getQueryData<ProjectOut[]>(["projects"]) ?? [])
      .map((p) => ({ id: p.id, name: p.name, state: p.state, port: p.port ?? p.http_port ?? null }))
      .sort((a, b) => a.name.localeCompare(b.name));
    const key = JSON.stringify(items);
    if (key === sent) return;
    sent = key;
    invoke("set_tray_projects", { projects: items }).catch(() => (sent = ""));
  }
  queryClient.getQueryCache().subscribe((event) => {
    const key = event.query.queryKey;
    if (key.length === 1 && key[0] === "projects") sync();
  });
  void listen<TrayAction>("tray-action", (event) => void act(event.payload));
}
