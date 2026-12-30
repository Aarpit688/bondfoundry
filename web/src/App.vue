<script setup lang="ts">
import { onMounted } from "vue";
import { RouterLink, RouterView } from "vue-router";
import DevBanner from "./components/DevBanner.vue";
import UserMenu from "./components/UserMenu.vue";
import TenantSwitcher from "./components/TenantSwitcher.vue";
import { useTenantStore } from "./stores/tenant";
import { useBondFoundryStore } from "./stores/bondfoundry";

const tenant = useTenantStore();
const bf = useBondFoundryStore();

onMounted(async () => {
  await tenant.loadTenants();
  await bf.refreshAll();
});
</script>

<template>
  <DevBanner />
  <header class="border-b border-slate-200 bg-white">
    <div class="mx-auto flex max-w-7xl items-center gap-6 px-6 py-3">
      <div class="flex items-baseline gap-2">
        <span class="text-lg font-semibold text-bond-700">BondFoundry</span>
        <span class="text-xs text-slate-400">v0.2</span>
      </div>
      <nav class="flex items-center gap-3 text-sm">
        <RouterLink to="/" class="rounded-sm px-2 py-1 hover:bg-slate-100" active-class="bg-slate-100 text-bond-700">Workspace</RouterLink>
        <RouterLink to="/advanced" class="rounded-sm px-2 py-1 hover:bg-slate-100" active-class="bg-slate-100 text-bond-700">Advanced</RouterLink>
        <RouterLink to="/eval" class="rounded-sm px-2 py-1 hover:bg-slate-100" active-class="bg-slate-100 text-bond-700">Eval</RouterLink>
      </nav>
      <div class="ml-auto flex items-center gap-3">
        <TenantSwitcher />
        <UserMenu />
      </div>
    </div>
  </header>
  <main class="mx-auto max-w-7xl px-6 py-6">
    <RouterView />
  </main>
</template>
