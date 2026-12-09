// Projects in sidebar order (grouped by version and edition, newest first), shared with Ctrl 1-9 and the palette.
import { computed } from "vue";
import type { ProjectOut } from "./live";
import { useProjects } from "./queries";

export function groupLabel(p: ProjectOut): string {
  return `${p.odoo_version} · ${p.edition === "enterprise" ? "Enterprise" : "Community"}`;
}

export function useProjectGroups() {
  const projects = useProjects();
  const groups = computed(() => {
    const byKey = new Map<string, ProjectOut[]>();
    for (const p of projects.data.value ?? []) byKey.set(groupLabel(p), [...(byKey.get(groupLabel(p)) ?? []), p]);
    return [...byKey.entries()]
      .sort(([a], [b]) => b.localeCompare(a, undefined, { numeric: true }))
      .map(([label, items]) => ({ label, items: [...items].sort((a, b) => a.name.localeCompare(b.name)) }));
  });
  const ordered = computed(() => groups.value.flatMap((g) => g.items));
  return { projects, groups, ordered };
}
