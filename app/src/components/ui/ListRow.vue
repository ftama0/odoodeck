<script setup lang="ts">
defineProps<{ title: string; subtitle?: string; tone?: "default" | "warning" | "error" }>();
</script>

<template>
  <div class="row" :class="tone && tone !== 'default' ? `row--${tone}` : ''">
    <slot name="leading" />
    <div class="text">
      <div class="title">{{ title }}</div>
      <div v-if="subtitle" class="subtitle">{{ subtitle }}</div>
    </div>
    <slot name="trailing" />
  </div>
</template>

<style scoped>
.row {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 48px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--divider);
}
.row:last-child {
  border-bottom: 0;
}
.row--warning {
  background: var(--warn-subtle);
}
.row--error {
  background: var(--err-subtle);
}
.text {
  flex: 1;
  min-width: 0;
}
.title {
  font-weight: 600;
}
.subtitle {
  margin-top: 2px;
  font-size: 12px;
  color: var(--text-muted);
  user-select: text;
}
</style>
