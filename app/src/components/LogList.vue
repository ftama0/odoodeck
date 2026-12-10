<script setup lang="ts">
// A virtual list (spec: GUI, State): only the rows in view are in the DOM, so 10,000 entries stay smooth.
import { openUrl } from "@tauri-apps/plugin-opener";
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import type { LogEntry } from "../stores/logs";

const props = defineProps<{ entries: LogEntry[]; empty: string }>();

const ROW = 20;
const OVERSCAN = 15;
const LABEL: Record<string, string> = { WARNING: "WARN", CRITICAL: "CRIT" };

const el = ref<HTMLElement>();
const scrollTop = ref(0);
const viewport = ref(0);
const follow = ref(true);
const expanded = reactive(new Set<number>());

function extra(entry: LogEntry): string[] {
  return entry.message.includes("\n") ? entry.message.split("\n").slice(1) : [];
}

function rows(entry: LogEntry): number {
  const more = extra(entry).length;
  return 1 + (more || entry.file ? 1 : 0) + (expanded.has(entry.seq) ? more : 0);
}

const offsets = computed(() => {
  const out = new Array<number>(props.entries.length + 1);
  out[0] = 0;
  props.entries.forEach((e, i) => (out[i + 1] = out[i] + rows(e) * ROW));
  return out;
});

function indexAt(y: number): number {
  let lo = 0;
  let hi = props.entries.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (offsets.value[mid + 1] <= y) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

const range = computed(() => {
  const start = Math.max(0, indexAt(scrollTop.value) - OVERSCAN);
  const end = Math.min(props.entries.length, indexAt(scrollTop.value + viewport.value) + OVERSCAN + 1);
  return { start, end, top: offsets.value[start] };
});
const visible = computed(() => props.entries.slice(range.value.start, range.value.end));
const total = computed(() => offsets.value[props.entries.length]);

function onScroll() {
  const box = el.value;
  if (!box) return;
  scrollTop.value = box.scrollTop;
  follow.value = box.scrollTop + box.clientHeight >= box.scrollHeight - ROW;
}

// New entries keep the view at the bottom unless the reader scrolled up.
watch(total, async () => {
  if (!follow.value || !el.value) return;
  await nextTick();
  el.value.scrollTop = el.value.scrollHeight;
  scrollTop.value = el.value.scrollTop;
});

let observer: ResizeObserver | undefined;
onMounted(() => {
  observer = new ResizeObserver(() => (viewport.value = el.value?.clientHeight ?? 0));
  if (el.value) {
    observer.observe(el.value);
    el.value.scrollTop = el.value.scrollHeight;
  }
});
onUnmounted(() => observer?.disconnect());

function toggle(entry: LogEntry) {
  if (expanded.has(entry.seq)) expanded.delete(entry.seq);
  else expanded.add(entry.seq);
}

function clock(entry: LogEntry): string {
  return entry.time ? entry.time.slice(11, 19) : "";
}

function head(entry: LogEntry): string {
  const first = entry.message.split("\n", 1)[0];
  return entry.logger ? `${entry.logger}: ${first}` : first;
}

function where(entry: LogEntry): string {
  if (!entry.file) return `${extra(entry).length} more lines`;
  const parts = entry.file.split(/[\\/]/);
  return `${parts.slice(-3).join("/")}:${entry.line}`;
}

function openInEditor(entry: LogEntry) {
  if (entry.file) void openUrl(`vscode://file/${entry.file.replace(/\\/g, "/")}:${entry.line ?? 1}`);
}
</script>

<template>
  <div ref="el" class="list mono" role="log" aria-live="off" @scroll="onScroll">
    <p v-if="!entries.length" class="empty">{{ empty }}</p>
    <div v-else class="spacer" :style="{ height: `${total}px` }">
      <div class="window" :style="{ transform: `translateY(${range.top}px)` }">
        <div v-for="e in visible" :key="e.seq" class="entry" :class="`lvl-${e.level.toLowerCase()}`">
          <div class="row" :title="e.message.split('\n', 1)[0]">
            <span class="time">{{ clock(e) }}</span>
            <span class="level">{{ LABEL[e.level] ?? e.level }}</span>
            <span class="text">{{ head(e) }}</span>
          </div>
          <div v-if="extra(e).length || e.file" class="row">
            <span class="time" />
            <span class="level" />
            <span class="text where" :title="e.file ?? undefined">{{ where(e) }}</span>
            <button v-if="extra(e).length" type="button" class="link" @click="toggle(e)">
              {{ expanded.has(e.seq) ? "Hide traceback" : "Show traceback" }}
            </button>
            <button v-if="e.file" type="button" class="link" @click="openInEditor(e)">Open in VS Code</button>
          </div>
          <template v-if="expanded.has(e.seq)">
            <div v-for="(line, i) in extra(e)" :key="i" class="row trace">{{ line }}</div>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.list {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 4px 0;
  font-size: 11.5px;
  color: var(--text-2);
  user-select: text;
}
.spacer {
  position: relative;
}
.window {
  position: absolute;
  inset: 0 0 auto 0;
}
.row {
  display: flex;
  gap: 12px;
  height: 20px;
  padding: 0 16px;
  line-height: 20px;
  white-space: nowrap;
}
.time {
  width: 60px;
  flex: none;
  color: var(--text-faint);
}
.level {
  width: 44px;
  flex: none;
  color: var(--ok-text);
}
.text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.where {
  color: var(--text-3);
}
.trace {
  padding-left: 136px;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--text-3);
}
.lvl-debug .level {
  color: var(--text-muted);
}
.lvl-warning .level {
  color: var(--warn-text);
}
.lvl-error,
.lvl-critical {
  background: var(--err-bg);
}
.lvl-error .level,
.lvl-critical .level {
  color: var(--err-text);
  font-weight: 500;
}
.lvl-error .row:first-child .text,
.lvl-critical .row:first-child .text {
  color: var(--text);
}
.link {
  flex: none;
  padding: 0;
  border: 0;
  background: none;
  font-family: var(--font-sans);
  font-size: 12px;
  font-weight: 500;
  color: var(--accent-text);
  cursor: pointer;
}
.empty {
  margin: 12px 16px;
  font-family: var(--font-sans);
  font-size: 12.5px;
  color: var(--text-muted);
}
</style>
