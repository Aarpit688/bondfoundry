<script setup lang="ts">
import { ref, onMounted } from "vue";

const me = ref<{ display_name?: string; actor_id?: string; backend?: string } | null>(null);

onMounted(async () => {
  try {
    const r = await fetch("/auth/me", { credentials: "include" });
    if (r.ok) me.value = await r.json();
  } catch { /* offline */ }
});

async function logout() {
  await fetch("/auth/logout", { method: "POST", credentials: "include" });
  window.location.href = "/";
}
</script>

<template>
  <div class="flex items-center gap-3 text-sm">
    <template v-if="me?.actor_id">
      <div class="text-right">
        <div class="font-medium leading-tight">{{ me.display_name }}</div>
        <div class="text-xs text-slate-400 leading-tight">{{ me.actor_id }} · {{ me.backend }}</div>
      </div>
      <button class="rounded-sm border border-slate-300 px-2 py-1 text-xs hover:bg-slate-50" @click="logout">
        Sign out
      </button>
    </template>
    <a v-else href="/auth/login" class="rounded-sm bg-bond-600 px-3 py-1 text-white hover:bg-bond-700">
      Sign in
    </a>
  </div>
</template>
