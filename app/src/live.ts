// Core events into caches and stores, so no screen polls (spec: GUI, State).
import type { QueryClient } from "@tanstack/vue-query";
import type { components } from "./api/schema";
import { onEvent } from "./events";
import { type LogEntry, useLogs } from "./stores/logs";

export type ProjectOut = components["schemas"]["ProjectOut"];
export type InstanceOut = components["schemas"]["InstanceOut"];

export function connectLive(queryClient: QueryClient) {
  const logs = useLogs();
  onEvent((event) => {
    if (event.type === "instance.state") {
      const info = event.data as InstanceOut;
      logs.onState(info.project_id, info.state);
      // "In use" on the Databases screen follows the instances.
      void queryClient.invalidateQueries({ queryKey: ["databases"] });
      queryClient.setQueryData<InstanceOut>(["instance", info.project_id], info);
      queryClient.setQueryData<ProjectOut[]>(["projects"], (list) =>
        list?.map((p) =>
          p.id === info.project_id
            ? { ...p, state: info.state, port: info.http_port ?? null, pid: info.pid ?? null, state_error: info.error ?? null }
            : p,
        ),
      );
    } else if (event.type === "instance.log") {
      const { project_id, entries } = event.data as { project_id: number; entries: LogEntry[] };
      logs.upsert(project_id, entries);
    } else if (event.type === "upgrade.changes") {
      const { project_id } = event.data as { project_id: number };
      void queryClient.invalidateQueries({ queryKey: ["upgrade-plan", project_id] });
    } else if (event.type === "job.done" || event.type === "job.failed") {
      // A sync or start may have changed the env state shown in the project list.
      void queryClient.invalidateQueries({ queryKey: ["projects"] });
      const kind = (event.data as { kind?: string }).kind ?? "";
      if (kind.startsWith("db.")) {
        void queryClient.invalidateQueries({ queryKey: ["databases"] });
        void queryClient.invalidateQueries({ queryKey: ["snapshots"] });
        void queryClient.invalidateQueries({ queryKey: ["project"] }); // a create or restore may link one
      }
      if (kind === "project.upgrade" || kind === "db.rollback") {
        void queryClient.invalidateQueries({ queryKey: ["upgrade-plan"] });
        void queryClient.invalidateQueries({ queryKey: ["snapshots"] });
      }
      if (kind.startsWith("versions.")) {
        void queryClient.invalidateQueries({ queryKey: ["versions"] });
        // A download changes what is installed; a sign-in changes what Enterprise shows.
        if (kind === "versions.download" || kind === "versions.connect")
          void queryClient.invalidateQueries({ queryKey: ["versions-remote"] });
      }
    }
  });
}
