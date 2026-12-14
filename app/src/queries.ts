import { useQuery } from "@tanstack/vue-query";
import { computed, type Ref, ref } from "vue";
import { api, requireApi } from "./core";

/** The plain-language message of a problem+json error from the core. */
export function problemMessage(error: unknown, fallback: string): string {
  if (error && typeof error === "object" && "title" in error) {
    const { title, detail } = error as { title: string; detail?: string };
    return detail ? `${title}: ${detail}` : title;
  }
  return error instanceof Error ? error.message : fallback;
}

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    enabled: computed(() => api.value !== null),
    staleTime: 60_000,
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/health");
      if (error || !data) throw new Error("The health check did not answer");
      return data;
    },
  });
}

export function useProjects() {
  return useQuery({
    queryKey: ["projects"],
    enabled: computed(() => api.value !== null),
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/projects");
      if (error || !data) throw new Error(problemMessage(error, "The project list did not load"));
      return data;
    },
  });
}

export function useProjectDetail(id: Ref<number>) {
  return useQuery({
    queryKey: ["project", id],
    enabled: computed(() => api.value !== null),
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/projects/{project_id}", {
        params: { path: { project_id: id.value } },
      });
      if (error || !data) throw new Error(problemMessage(error, "The project did not load"));
      return data;
    },
  });
}

export function useInstance(id: Ref<number>) {
  return useQuery({
    queryKey: ["instance", id],
    enabled: computed(() => api.value !== null),
    staleTime: Infinity, // kept current by instance.state events
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/projects/{project_id}/instance", {
        params: { path: { project_id: id.value } },
      });
      if (error || !data) throw new Error(problemMessage(error, "The instance state did not load"));
      return data;
    },
  });
}

/** An Error that keeps the core's error code, so a screen can say what to do about it. */
export class CoreError extends Error {
  constructor(
    message: string,
    readonly code?: string,
  ) {
    super(message);
  }
}

function coreError(error: unknown, fallback: string): CoreError {
  const code = error && typeof error === "object" && "code" in error ? String(error.code) : undefined;
  return new CoreError(problemMessage(error, fallback), code);
}

export function useDatabases() {
  return useQuery({
    queryKey: ["databases"],
    enabled: computed(() => api.value !== null),
    // A stopped server or a missing password won't fix itself in a second; a dropped request to the core may.
    retry: (failures, error) => !(error instanceof CoreError && error.code) && failures < 3,
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/databases");
      if (error || !data) throw coreError(error, "The database list did not load");
      return data;
    },
  });
}

export function useSnapshots(name: Ref<string>) {
  return useQuery({
    queryKey: ["snapshots", name],
    enabled: computed(() => api.value !== null && name.value !== ""),
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/databases/{name}/snapshots", {
        params: { path: { name: name.value } },
      });
      if (error || !data) throw coreError(error, "The snapshots did not load");
      return data;
    },
  });
}

export function useVersions() {
  return useQuery({
    queryKey: ["versions"],
    enabled: computed(() => api.value !== null),
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/versions");
      if (error || !data) throw coreError(error, "The version list did not load");
      return data;
    },
  });
}

/** Series on GitHub: one network call, so kept for 10 minutes and asked again only on demand. */
export function useRemoteVersions() {
  return useQuery({
    queryKey: ["versions-remote"],
    enabled: computed(() => api.value !== null),
    staleTime: 600_000,
    retry: (failures, error) => !(error instanceof CoreError && error.code) && failures < 2,
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/versions/remote");
      if (error || !data) throw coreError(error, "GitHub did not answer");
      return data;
    },
  });
}

export function useProjectGit(id: Ref<number>) {
  return useQuery({
    queryKey: ["git", id],
    enabled: computed(() => api.value !== null),
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/projects/{project_id}/git", {
        params: { path: { project_id: id.value } },
      });
      if (error || !data) throw coreError(error, "The repositories did not load");
      return data;
    },
  });
}

export function useUpgradePlan(id: Ref<number>, enabled: Ref<boolean> = ref(true)) {
  return useQuery({
    queryKey: ["upgrade-plan", id],
    enabled: computed(() => api.value !== null && enabled.value),
    retry: false,
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/projects/{project_id}/upgrade/plan", {
        params: { path: { project_id: id.value } },
      });
      if (error || !data) throw coreError(error, "The upgrade plan did not load");
      return data;
    },
  });
}

export function useProjectModules(id: Ref<number>) {
  return useQuery({
    queryKey: ["modules", id],
    enabled: computed(() => api.value !== null),
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/projects/{project_id}/modules", {
        params: { path: { project_id: id.value } },
      });
      if (error || !data) throw coreError(error, "The modules did not load");
      return data;
    },
  });
}

/** The repair the core made to a damaged state.db when it started; null when the file was sound. */
export function useStateRepair() {
  return useQuery({
    queryKey: ["state-repair"],
    enabled: computed(() => api.value !== null),
    staleTime: Infinity,
    queryFn: async () => {
      const { data, error } = await requireApi().GET("/api/v1/state/repair");
      if (error) throw new Error(problemMessage(error, "The repair notice did not load"));
      return data ?? null;
    },
  });
}
