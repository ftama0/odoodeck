// Native notifications when a job or an instance start or stop finishes while the window is hidden or minimized.
import type { QueryClient } from "@tanstack/vue-query";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { isPermissionGranted, requestPermission, sendNotification } from "@tauri-apps/plugin-notification";
import { type Job, onEvent } from "./events";
import type { InstanceOut, ProjectOut } from "./live";

// Titles per job kind: [done, failed]. Instance starts and restarts are told by instance.state instead.
const JOB_TITLES: Record<string, [string, string]> = {
  "db.create": ["Database created", "Database not created"],
  "db.snapshot": ["Snapshot taken", "Snapshot failed"],
  "db.rollback": ["Database rolled back", "Rollback failed"],
  "db.backup": ["Backup saved", "Backup failed"],
  "db.restore": ["Database restored", "Restore failed"],
  "env.sync": ["Environment synced", "Sync failed"],
  "project.upgrade": ["Upgrade finished", "Upgrade failed"],
  "project.modules": ["Modules updated", "Module update failed"],
  "versions.download": ["Odoo downloaded", "Download failed"],
  "versions.update": ["Odoo source updated", "Source update failed"],
  "versions.check": ["Update check finished", "Update check failed"],
  "versions.connect": ["Enterprise connected", "Enterprise sign-in failed"],
  "workspace.scan": ["Folder scanned", "Scan failed"],
  "health.fix": ["Fix applied", "Fix failed"],
};
const SKIP = new Set(["instance.start", "instance.restart"]);

let allowed: boolean | null = null;

async function permitted(): Promise<boolean> {
  if (allowed === null) {
    allowed = (await isPermissionGranted()) || (await requestPermission()) === "granted";
  }
  return allowed;
}

async function windowAway(): Promise<boolean> {
  const win = getCurrentWindow();
  return !(await win.isVisible()) || (await win.isMinimized());
}

/** First line only, kept short: error texts are written for the user, a traceback is not. */
function short(text?: string | null): string | undefined {
  const line = text?.split("\n")[0].trim();
  if (!line) return undefined;
  return line.length > 160 ? `${line.slice(0, 159)}…` : line;
}

async function notify(title: string, body?: string) {
  try {
    if ((await windowAway()) && (await permitted())) sendNotification(body ? { title, body } : { title });
  } catch {
    // A notification is a courtesy; never let it break event handling.
  }
}

export function connectNotifications(queryClient: QueryClient) {
  const last = new Map<number, string>();
  const projectName = (id: number) =>
    queryClient.getQueryData<ProjectOut[]>(["projects"])?.find((p) => p.id === id)?.name ?? "A project";

  onEvent((event) => {
    if (event.type === "job.done" || event.type === "job.failed") {
      const job = event.data as Job;
      if (SKIP.has(job.kind) || job.state === "cancelled") return;
      const [done, failed] = JOB_TITLES[job.kind] ?? ["Task finished", "Task failed"];
      if (job.state === "done") void notify(done);
      else void notify(failed, short(job.error));
    } else if (event.type === "instance.state") {
      const info = event.data as InstanceOut;
      const previous = last.get(info.project_id);
      last.set(info.project_id, info.state);
      if (previous === info.state) return;
      const name = projectName(info.project_id);
      const where = info.http_port ? `localhost:${info.http_port}` : undefined;
      if (info.state === "running") void notify(`${name} is running`, where);
      else if (info.state === "stopped") void notify(`${name} stopped`);
      else if (info.state === "failed") void notify(`${name} failed`, short(info.error));
    }
  });
}
