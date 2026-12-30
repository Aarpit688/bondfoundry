<script setup lang="ts">
import { useTenantStore } from "../stores/tenant";

const tenant = useTenantStore();
</script>

<template>
  <select
    v-model="tenant.activeTenantId"
    class="rounded-sm border border-slate-300 bg-white px-2 py-1 text-sm"
    @change="tenant.setActiveTenant(tenant.activeTenantId)"
    title="Active tenant — every request adds X-Tenant-Id"
  >
    <option v-for="t in tenant.tenants" :key="t.id" :value="t.id">{{ t.name || t.id }}</option>
    <option v-if="!tenant.tenants.length" :value="tenant.activeTenantId">{{ tenant.activeTenantId }}</option>
  </select>
</template>
