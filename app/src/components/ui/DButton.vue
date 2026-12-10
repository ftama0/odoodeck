<script setup lang="ts">
withDefaults(
  defineProps<{
    variant?: "primary" | "secondary" | "ghost" | "danger";
    size?: "sm" | "md";
    disabled?: boolean;
  }>(),
  { variant: "secondary", size: "md", disabled: false },
);
</script>

<template>
  <button type="button" class="btn" :class="[`btn--${variant}`, `btn--${size}`]" :disabled="disabled">
    <slot />
  </button>
</template>

<style scoped>
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  height: var(--control-h);
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: var(--radius);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
}
.btn--sm {
  height: 28px;
  padding: 0 10px;
  border-radius: 7px;
  font-size: 12px;
}
.btn--primary {
  background: var(--accent);
  color: var(--on-accent);
}
.btn--primary:hover:not(:disabled) {
  background: var(--accent-hover);
}
.btn--secondary {
  background: var(--bg);
  border-color: var(--border-strong);
  color: var(--text);
}
.btn--secondary:hover:not(:disabled),
.btn--ghost:hover:not(:disabled) {
  background: var(--bg-hover);
}
.btn--ghost {
  background: transparent;
  color: var(--text-3);
}
.btn--danger {
  background: var(--bg);
  border-color: var(--err-border);
  color: var(--err-text);
}
.btn:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
