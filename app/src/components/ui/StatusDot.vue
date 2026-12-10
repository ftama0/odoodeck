<script setup lang="ts">
defineProps<{ status: "ok" | "warning" | "error" | "idle" | "busy" }>();
</script>

<template>
  <span class="dot" :class="`dot--${status}`" aria-hidden="true" />
</template>

<style scoped>
.dot {
  display: inline-block;
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.dot--ok {
  background: var(--ok);
}
.dot--warning {
  background: var(--warn);
}
.dot--error {
  background: var(--err);
}
.dot--busy {
  background: var(--accent);
  animation: pulse 1.2s ease-in-out infinite;
}
.dot--idle {
  border: 1.5px solid var(--idle);
}
@keyframes pulse {
  50% {
    opacity: 0.35;
  }
}
</style>
