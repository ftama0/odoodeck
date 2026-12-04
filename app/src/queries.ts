import { useQuery } from "@tanstack/vue-query";
import { computed } from "vue";
import { api, requireApi } from "./core";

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
