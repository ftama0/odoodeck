<script setup lang="ts">
const model = defineModel<string>({ required: true });
defineProps<{ tabs: { id: string; label: string; count?: number; disabled?: string }[] }>();
</script>

<template>
  <div class="tabs" role="tablist">
    <button
      v-for="tab in tabs"
      :key="tab.id"
      type="button"
      role="tab"
      class="tab"
      :class="{ active: model === tab.id }"
      :aria-selected="model === tab.id"
      :disabled="!!tab.disabled"
      :title="tab.disabled"
      @click="model = tab.id"
    >
      {{ tab.label }}<span v-if="tab.count !== undefined" class="count">{{ tab.count }}</span>
    </button>
  </div>
</template>

<style scoped>
.tabs {
  display: flex;
  gap: 20px;
  border-bottom: 1px solid var(--border);
}
.tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0;
  border: 0;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
  background: none;
  color: var(--text-3);
  font-weight: 500;
  cursor: pointer;
}
.tab:disabled {
  opacity: 0.5;
  cursor: default;
}
.tab.active {
  border-bottom-color: var(--accent);
  color: var(--text);
}
.count {
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: var(--accent-soft);
  color: var(--accent-text);
  font-size: 11px;
  font-weight: 600;
  line-height: 18px;
}
</style>
