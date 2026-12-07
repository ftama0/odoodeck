import { useQuery } from "@tanstack/vue-query";
import { computed, type Ref } from "vue";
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
