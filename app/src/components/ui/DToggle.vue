<script setup lang="ts">
const model = defineModel<boolean>({ required: true });
defineProps<{ label: string; hint?: string }>();
</script>

<template>
  <label class="toggle">
    <input v-model="model" type="checkbox" role="switch" class="sr-only" />
    <span class="track" :class="{ on: model }" aria-hidden="true"><span class="knob" /></span>
    <span><span class="label">{{ label }}</span> <span v-if="hint" class="hint">· {{ hint }}</span></span>
  </label>
</template>

<style scoped>
.toggle {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
.track {
  position: relative;
  flex: none;
  width: 32px;
  height: 18px;
  border-radius: 9px;
  background: var(--control-off);
  transition: background 0.15s;
}
.track.on {
  background: var(--accent);
}
.knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: var(--knob);
  transition: left 0.15s;
}
.track.on .knob {
  left: 16px;
}
.toggle:has(:focus-visible) .track {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.label {
  font-weight: 500;
}
.hint {
  color: var(--text-muted);
}
</style>
