<script setup lang="ts">
// The window opens here: first run (no projects) goes to the import wizard, otherwise to Health.
import { watchEffect } from "vue";
import { useRouter } from "vue-router";
import { useProjects } from "../queries";

const router = useRouter();
const projects = useProjects();

watchEffect(() => {
  if (projects.data.value) void router.replace(projects.data.value.length ? "/health" : "/import");
  else if (projects.isError.value) void router.replace("/health");
});
</script>

<template>
  <div />
</template>
