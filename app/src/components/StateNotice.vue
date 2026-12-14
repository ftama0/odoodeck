<script setup lang="ts">
// Shown once after the core found state.db damaged at start and rebuilt it (or had to start a new one).
import { computed, ref } from "vue";
import { useStateRepair } from "../queries";
import DButton from "./ui/DButton.vue";

const repair = useStateRepair();
const dismissed = ref(false);
const notice = computed(() => (dismissed.value ? null : repair.data.value));
const projects = computed(() => notice.value?.recovered.projects ?? 0);
</script>

<template>
  <div v-if="notice" class="state-notice" role="alert">
    <div class="text">
      <strong v-if="notice.fresh">
        OdooDeck's data file was damaged and could not be read, so a new one was started.
      </strong>
      <strong v-else>OdooDeck's data file was damaged and has been rebuilt.</strong>
      <span v-if="notice.fresh">
        Import your workspace again to list your projects. Project folders and databases were not touched.
      </span>
      <span v-else>
        {{ projects === 1 ? "1 project was" : `${projects} projects were` }} recovered. If one is missing, import its
        workspace again; project folders and databases were not touched.
      </span>
      <span class="path">The damaged file is kept in {{ notice.backup }}</span>
    </div>
    <DButton size="sm" variant="ghost" @click="dismissed = true">Dismiss</DButton>
  </div>
</template>

<style scoped>
.state-notice {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin: 16px 28px 0;
  padding: 12px 16px;
  border: 1px solid var(--warn-border);
  border-radius: var(--radius-lg);
  background: var(--warn-bg);
  color: var(--warn-text);
}
.text {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 4px;
  user-select: text;
}
.path {
  font-size: 12px;
  opacity: 0.85;
  word-break: break-all;
}
</style>
