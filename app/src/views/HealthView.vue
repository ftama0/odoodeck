<script setup lang="ts">
import { Check, Copy, RefreshCw } from "lucide-vue-next";
import { computed, ref } from "vue";
import DButton from "../components/ui/DButton.vue";
import ListRow from "../components/ui/ListRow.vue";
import StatusDot from "../components/ui/StatusDot.vue";
import { useHealth } from "../queries";

const health = useHealth();
const copied = ref<string | null>(null);

const summary = computed(() => {
  const checks = health.data.value?.checks ?? [];
  const issues = checks.filter((c) => c.status !== "ok").length;
  return issues === 0 ? `All ${checks.length} checks pass` : `${issues} of ${checks.length} checks need attention`;
});

async function copy(id: string, text: string) {
  await navigator.clipboard.writeText(text);
  copied.value = id;
  setTimeout(() => (copied.value = null), 1500);
}
</script>

<template>
  <div class="page">
    <header class="head">
      <div class="grow">
        <h1>Health</h1>
        <p v-if="health.data.value">{{ summary }}</p>
        <p v-else-if="health.isError.value">The core did not answer. {{ health.error.value?.message }}</p>
        <p v-else>Checking your machine…</p>
      </div>
      <DButton :disabled="health.isFetching.value" @click="health.refetch()">
        <RefreshCw :size="14" :class="{ spin: health.isFetching.value }" />Check again
      </DButton>
    </header>

    <div v-if="health.data.value" class="card">
      <ListRow
        v-for="check in health.data.value.checks"
        :key="check.id"
        :title="check.label"
        :subtitle="check.detail"
        :tone="check.status === 'ok' ? 'default' : check.status"
      >
        <template #leading><StatusDot :status="check.status" /></template>
        <template #trailing>
          <DButton v-if="check.fix?.command" size="sm" @click="copy(check.id, check.fix.command)">
            <Check v-if="copied === check.id" :size="13" /><Copy v-else :size="13" />
            {{ copied === check.id ? "Copied" : check.fix.command }}
          </DButton>
          <span v-else-if="check.fix" class="fix">{{ check.fix.label }}</span>
        </template>
      </ListRow>
    </div>
  </div>
</template>

<style scoped>
.page {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 22px 28px;
}
.head {
  display: flex;
  align-items: flex-end;
  gap: 12px;
}
.grow {
  flex: 1;
}
h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.3px;
}
p {
  margin: 4px 0 0;
  color: var(--text-muted);
}
.card {
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  overflow: hidden;
}
.fix {
  font-size: 12px;
  color: var(--text-muted);
}
.spin {
  animation: spin 0.8s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
