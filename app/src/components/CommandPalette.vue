<script setup lang="ts">
// Command palette (mockup: Palette), Ctrl K. Also owns the shortcuts that work on every screen: Ctrl K, Ctrl 1-9.
import { useQueryClient } from "@tanstack/vue-query";
import { openUrl, revealItemInDir } from "@tauri-apps/plugin-opener";
import {
  Activity,
  ArrowUp,
  Camera,
  Database,
  Download,
  ExternalLink,
  FileText,
  FolderInput,
  FolderPlus,
  GitBranch,
  type LucideIcon,
  Monitor,
  Moon,
  PanelBottom,
  Play,
  RotateCw,
  Search,
  Settings2,
  Square,
  Sun,
} from "lucide-vue-next";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import type { components } from "../api/schema";
import type { ProjectOut } from "../live";
import { groupLabel, useProjectGroups } from "../projectOrder";
import { type IntentKind, useCommands } from "../stores/commands";
import { useLogs } from "../stores/logs";
import { setTheme, theme, THEME_CHOICES, type ThemeChoice } from "../theme";
import StatusDot from "./ui/StatusDot.vue";

type Section = "Suggested" | "Projects" | "Commands";
type Item = {
  id: string;
  section: Section;
  label: string;
  detail?: string;
  keys?: string;
  icon?: LucideIcon;
  dot?: "ok" | "warning" | "error" | "idle" | "busy";
  run: () => void;
};

const commands = useCommands();
const logs = useLogs();
const route = useRoute();
const router = useRouter();
const queryClient = useQueryClient();
const { ordered } = useProjectGroups();

const dialog = ref<HTMLDialogElement | null>(null);
const input = ref<HTMLInputElement | null>(null);
const list = ref<HTMLElement | null>(null);
const query = ref("");
const active = ref(0);

const currentId = computed(() => (route.name === "project" ? Number(route.params.id) : null));
const current = computed(() => ordered.value.find((p) => p.id === currentId.value) ?? null);

function close() {
  commands.paletteOpen = false;
}

function ask(kind: IntentKind, p: ProjectOut) {
  commands.request(kind, p.id);
  const tab = kind === "snapshot" ? "/database" : "";
  if (currentId.value !== p.id || tab) void router.push(`/projects/${p.id}${tab}`);
}

function go(path: string) {
  void router.push(path);
}

function dot(p: ProjectOut): Item["dot"] {
  if (p.error || p.state === "failed") return "error";
  if (p.state === "running") return "ok";
  if (p.state === "starting" || p.state === "stopping") return "busy";
  return p.needs_setup ? "warning" : "idle";
}

function status(p: ProjectOut): string {
  if (p.error) return "folder missing";
  if (p.state === "running") return p.port ? `running on :${p.port}` : "running";
  if (p.state === "failed") return "failed";
  if (p.state === "starting" || p.state === "stopping") return p.state;
  return p.needs_setup ? "needs setup" : "stopped";
}

const active_states = ["starting", "running", "stopping"];

function projectCommands(p: ProjectOut, isCurrent: boolean): Item[] {
  const items: Item[] = [];
  const running = p.state === "running";
  const suffix = isCurrent ? undefined : p.name;
  if (active_states.includes(p.state)) {
    items.push({ id: `stop-${p.id}`, section: "Commands", label: `Stop ${p.name}`, icon: Square, run: () => ask("stop", p) });
  } else if (!p.error) {
    items.push({
      id: `start-${p.id}`,
      section: "Commands",
      label: `Start ${p.name}`,
      detail: groupLabel(p),
      icon: Play,
      run: () => ask("start", p),
    });
  }
  if (!isCurrent) return items;
  if (running) {
    items.push({
      id: `restart-${p.id}`,
      section: "Commands",
      label: `Restart ${p.name}`,
      keys: "Ctrl Shift R",
      icon: RotateCw,
      run: () => ask("restart", p),
    });
    if (p.port)
      items.push({
        id: `open-${p.id}`,
        section: "Commands",
        label: `Open localhost:${p.port}`,
        detail: suffix,
        icon: ExternalLink,
        run: () => void openUrl(`http://localhost:${p.port}`),
      });
  }
  const plan = queryClient.getQueryData<components["schemas"]["UpgradePlan"]>(["upgrade-plan", p.id]);
  const changed = plan?.modules.filter((m) => m.action !== "nothing").length ?? 0;
  items.push({
    id: `upgrade-${p.id}`,
    section: "Commands",
    label: changed ? "Review smart upgrade" : "Smart upgrade",
    detail: changed ? `${p.name}, ${changed} module${changed === 1 ? "" : "s"} changed` : p.name,
    keys: "Ctrl Shift U",
    icon: ArrowUp,
    run: () => ask("upgrade", p),
  });
  const detail = queryClient.getQueryData<components["schemas"]["ProjectDetail"]>(["project", p.id]);
  if (detail?.database)
    items.push({
      id: `snapshot-${p.id}`,
      section: "Commands",
      label: `Snapshot ${detail.database}`,
      keys: "Ctrl Shift S",
      icon: Camera,
      run: () => ask("snapshot", p),
    });
  items.push(
    {
      id: "dock",
      section: "Commands",
      label: logs.dockOpen ? "Hide the log dock" : "Show the log dock",
      keys: "Ctrl J",
      icon: PanelBottom,
      run: () => (logs.dockOpen = !logs.dockOpen),
    },
    { id: `git-${p.id}`, section: "Commands", label: "Show Git", detail: p.name, icon: GitBranch, run: () => go(`/projects/${p.id}/git`) },
    {
      id: `toml-${p.id}`,
      section: "Commands",
      label: "Show project.toml in Explorer",
      detail: p.name,
      icon: FileText,
      run: () => void revealItemInDir(p.toml_path),
    },
  );
  return items;
}

const GLOBAL: Item[] = [
  { id: "versions", section: "Commands", label: "Download an Odoo version…", icon: Download, run: () => go("/versions") },
  { id: "restore", section: "Commands", label: "Restore a database backup…", icon: Database, run: () => go("/databases") },
  { id: "databases", section: "Commands", label: "Show databases", icon: Database, run: () => go("/databases") },
  { id: "new-project", section: "Commands", label: "New project…", icon: FolderPlus, run: () => go("/projects/new") },
  { id: "import", section: "Commands", label: "Import a workspace…", icon: FolderInput, run: () => go("/import") },
  { id: "health", section: "Commands", label: "Run health checks", icon: Activity, run: () => go("/health") },
  { id: "settings", section: "Commands", label: "Settings", icon: Settings2, run: () => go("/settings") },
];

const THEME_ICONS: Record<ThemeChoice, LucideIcon> = { system: Monitor, light: Sun, dark: Moon };

function themeCommands(): Item[] {
  return THEME_CHOICES.map((c) => ({
    id: `theme-${c.id}`,
    section: "Commands",
    label: `Theme: ${c.label}`,
    detail: theme.value === c.id ? "current" : undefined,
    icon: THEME_ICONS[c.id],
    run: () => setTheme(c.id),
  }));
}

const all = computed<Item[]>(() => {
  void commands.paletteOpen; // rebuilt each time the palette opens, so cached plans and details are fresh
  const cur = current.value;
  const projects: Item[] = ordered.value.map((p, i) => ({
    id: `project-${p.id}`,
    section: "Projects",
    label: p.name,
    detail: `${groupLabel(p)} · ${status(p)}`,
    keys: i < 9 ? `Ctrl ${i + 1}` : undefined,
    dot: dot(p),
    run: () => go(`/projects/${p.id}`),
  }));
  const forCurrent = cur ? projectCommands(cur, true) : [];
  const others = ordered.value.filter((p) => p.id !== cur?.id).flatMap((p) => projectCommands(p, false));
  return [...forCurrent, ...projects, ...GLOBAL, ...themeCommands(), ...others];
});

const suggested = computed<Item[]>(() => {
  const cur = current.value;
  const out: Item[] = [];
  if (cur) {
    const own = all.value.filter((i) => i.section === "Commands" && i.id.endsWith(`-${cur.id}`));
    const upgrade = own.find((i) => i.id.startsWith("upgrade-") && i.label.startsWith("Review"));
    if (upgrade) out.push(upgrade);
    const startStop = own.find((i) => i.id.startsWith("start-") || i.id.startsWith("restart-"));
    if (startStop) out.push(startStop);
    const snap = own.find((i) => i.id.startsWith("snapshot-"));
    if (snap) out.push(snap);
  } else {
    const stopped = ordered.value.find((p) => !active_states.includes(p.state) && !p.error);
    if (stopped) out.push(...projectCommands(stopped, false).filter((i) => i.id.startsWith("start-")));
  }
  return out.slice(0, 3).map((i) => ({ ...i, section: "Suggested" as const }));
});

function own(i: Item): boolean {
  return currentId.value !== null && i.id.endsWith(`-${currentId.value}`);
}

const visible = computed<Item[]>(() => {
  const raw = query.value.trimStart();
  const commandsOnly = raw.startsWith(">");
  const text = (commandsOnly ? raw.slice(1) : raw).trim().toLowerCase();
  if (!text && !commandsOnly) {
    const shown = new Set(suggested.value.map((i) => i.id));
    return [
      ...suggested.value,
      ...all.value.filter((i) => i.section === "Projects"),
      // Start and stop of other projects only show when searched for.
      ...all.value.filter(
        (i) => i.section === "Commands" && !shown.has(i.id) && !(/^(start|stop)-/.test(i.id) && !own(i)),
      ),
    ];
  }
  const tokens = text.split(/\s+/).filter(Boolean);
  const hits = all.value.filter((i) => {
    if (commandsOnly && i.section !== "Commands") return false;
    const hay = `${i.label} ${i.detail ?? ""}`.toLowerCase();
    return tokens.every((t) => hay.includes(t));
  });
  // Labels that start with what was typed come first; otherwise the order stays.
  const first = tokens[0] ?? "";
  return [...hits].sort((a, b) => Number(!a.label.toLowerCase().startsWith(first)) - Number(!b.label.toLowerCase().startsWith(first)));
});

const sections = computed(() => {
  const out: { name: Section; items: { item: Item; index: number }[] }[] = [];
  visible.value.forEach((item, index) => {
    const last = out[out.length - 1];
    if (last && last.name === item.section) last.items.push({ item, index });
    else out.push({ name: item.section, items: [{ item, index }] });
  });
  return out;
});

watch(query, () => (active.value = 0));

watch(
  () => commands.paletteOpen,
  async (open) => {
    if (open) {
      query.value = "";
      active.value = 0;
      await nextTick();
      if (!dialog.value?.open) dialog.value?.showModal();
      input.value?.focus();
    } else if (dialog.value?.open) dialog.value.close();
  },
);

function runItem(item: Item | undefined) {
  if (!item) return;
  close();
  item.run();
}

async function move(step: number) {
  const n = visible.value.length;
  if (!n) return;
  active.value = (active.value + step + n) % n;
  await nextTick();
  list.value?.querySelector(`[data-index="${active.value}"]`)?.scrollIntoView({ block: "nearest" });
}

function onKeydown(event: KeyboardEvent) {
  // Keys typed here stay here: the project screen's shortcuts must not fire behind the palette.
  event.stopPropagation();
  if (event.key === "ArrowDown") {
    event.preventDefault();
    void move(1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    void move(-1);
  } else if (event.key === "Enter") {
    event.preventDefault();
    runItem(visible.value[active.value]);
  } else if (event.ctrlKey && event.key.toLowerCase() === "k") {
    event.preventDefault();
    close();
  }
}

function onGlobalKey(event: KeyboardEvent) {
  if (!event.ctrlKey || event.altKey || event.shiftKey) return;
  if (event.key.toLowerCase() === "k") {
    event.preventDefault();
    commands.paletteOpen = !commands.paletteOpen;
  } else if (/^[1-9]$/.test(event.key)) {
    const p = ordered.value[Number(event.key) - 1];
    if (p) {
      event.preventDefault();
      go(`/projects/${p.id}`);
    }
  }
}

onMounted(() => window.addEventListener("keydown", onGlobalKey));
onUnmounted(() => window.removeEventListener("keydown", onGlobalKey));
</script>

<template>
  <dialog ref="dialog" class="palette" aria-label="Command palette" @cancel.prevent="close" @click.self="close" @keydown="onKeydown">
    <div class="search">
      <Search :size="17" class="glass" />
      <label for="palette-input" class="sr-only">Command</label>
      <input
        id="palette-input"
        ref="input"
        v-model="query"
        type="text"
        role="combobox"
        aria-controls="palette-list"
        :aria-activedescendant="visible.length ? `palette-item-${active}` : undefined"
        aria-expanded="true"
        autocomplete="off"
        spellcheck="false"
        placeholder="Type a command or search projects…"
      />
      <kbd>Esc</kbd>
    </div>
    <div id="palette-list" ref="list" class="list" role="listbox">
      <p v-if="!visible.length" class="empty">Nothing matches “{{ query }}”.</p>
      <template v-for="section in sections" :key="section.name">
        <div class="section" role="presentation">{{ section.name }}</div>
        <div
          v-for="{ item, index } in section.items"
          :id="`palette-item-${index}`"
          :key="`${section.name}-${item.id}`"
          :data-index="index"
          role="option"
          :aria-selected="index === active"
          class="row"
          :class="{ active: index === active }"
          @mousemove="active = index"
          @click="runItem(item)"
        >
          <StatusDot v-if="item.dot" :status="item.dot" class="dot" />
          <component :is="item.icon" v-else-if="item.icon" :size="16" class="icon" />
          <span class="label">{{ item.label }}<span v-if="item.detail" class="detail"> · {{ item.detail }}</span></span>
          <kbd v-if="index === active" class="enter">Enter</kbd>
          <span v-else-if="item.keys" class="keys">{{ item.keys }}</span>
        </div>
      </template>
    </div>
    <div class="foot">
      <span>↑ ↓ to move</span><span>Enter to run</span><span>Esc to close</span>
      <span class="grow" />
      <span>Type <strong>&gt;</strong> for commands only</span>
    </div>
  </dialog>
</template>

<style scoped>
.palette {
  width: 640px;
  max-width: calc(100vw - 48px);
  margin: 92px auto auto;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--bg);
  color: var(--text);
  box-shadow: var(--shadow-dialog);
  overflow: hidden;
}
.palette::backdrop {
  background: var(--backdrop);
}
.search {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 52px;
  padding: 0 16px;
  border-bottom: 1px solid var(--divider);
}
.glass {
  color: var(--text-muted);
  flex: none;
}
.search input {
  flex: 1;
  height: 32px;
  border: 0;
  outline: none;
  background: transparent;
  font: inherit;
  font-size: 15px;
  color: var(--text);
}
kbd {
  padding: 2px 6px;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: var(--bg-subtle);
  font-family: var(--font-sans);
  font-size: 11px;
  color: var(--text-2);
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
.list {
  max-height: min(440px, calc(100vh - 260px));
  padding: 6px;
  overflow: auto;
}
.empty {
  margin: 0;
  padding: 14px 10px;
  color: var(--text-muted);
}
.section {
  padding: 10px 10px 4px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.5px;
  text-transform: uppercase;
  color: var(--text-muted);
}
.section:first-child {
  padding-top: 8px;
}
.row {
  display: flex;
  align-items: center;
  gap: 12px;
  height: 40px;
  padding: 0 10px;
  border-radius: 8px;
  cursor: pointer;
}
.row.active {
  background: var(--accent-subtle);
}
.icon {
  flex: none;
  color: var(--text-2);
}
.row.active .icon {
  color: var(--accent);
}
.dot {
  margin: 0 4px;
}
.label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.detail {
  color: var(--text-muted);
}
.keys {
  font-size: 11.5px;
  color: var(--text-muted);
}
.enter {
  border-color: transparent;
  background: var(--accent-soft);
  color: var(--accent-text);
}
.foot {
  display: flex;
  align-items: center;
  gap: 16px;
  height: 38px;
  padding: 0 16px;
  border-top: 1px solid var(--divider);
  background: var(--bg-subtle);
  font-size: 11.5px;
  color: var(--text-muted);
}
.foot strong {
  color: var(--text-2);
  font-weight: 600;
}
.grow {
  flex: 1;
}
</style>
