<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { api } from "../api";
import { useBondFoundryStore } from "../stores/bondfoundry";

const bf = useBondFoundryStore();
const tools = ref<any[]>([]);
const resources = ref<any>(null);

onMounted(async () => {
  await bf.refreshAll();
  try {
    const tr = await api.get<{ tools: any[] }>("/mcp/tools");
    tools.value = tr.tools ?? [];
    resources.value = await api.get<any>("/mcp/resources");
  } catch { /* not running */ }
});

const auditEntries = computed(() => bf.audit ?? []);

// "2024-12-16T09:30:00+00:00" -> "2024-12-16 09:30:00"
function shortTs(ts: string | null | undefined): string {
  return (ts ?? "").replace("T", " ").replace(/(\.\d+)?(Z|[+-]\d{2}:\d{2})$/, "");
}
</script>

<template>
  <div class="grid grid-cols-1 2xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] gap-6">
    <section>
      <h2 class="text-sm font-semibold mb-2">Audit feed</h2>
      <div class="max-h-[60vh] overflow-y-auto rounded-sm border border-slate-200 bg-white">
        <table class="w-full text-xs">
          <thead><tr class="bg-slate-50 text-left text-slate-500"><th class="p-2">Time</th><th class="p-2">Actor</th><th class="p-2">Tool</th><th class="p-2">Event</th><th class="p-2">Rule</th></tr></thead>
          <tbody>
            <tr v-for="e in auditEntries" :key="e.id" class="border-t border-slate-100 align-top">
              <td class="p-2 font-mono whitespace-nowrap">{{ shortTs(e.ts) }}</td>
              <td class="p-2 whitespace-nowrap">{{ e.actor_id }}</td>
              <td class="p-2 font-mono whitespace-nowrap">{{ e.tool }}</td>
              <td class="p-2 whitespace-nowrap" :class="e.event_type === 'POLICY_VIOLATION' ? 'font-semibold text-red-700' : ''">{{ e.event_type }}</td>
              <td class="p-2 min-w-[16rem] text-slate-600">{{ e.rule_text }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
    <section>
      <h2 class="text-sm font-semibold mb-2">MCP introspection</h2>
      <div class="rounded-sm border border-slate-200 bg-white p-3 mb-3">
        <div class="text-xs uppercase tracking-wide text-slate-500 mb-1">Tools ({{ tools.length }})</div>
        <ul class="text-xs space-y-1">
          <li v-for="t in tools" :key="t.name"><span class="font-mono">{{ t.name }}</span> <span class="text-slate-500">{{ t.description }}</span></li>
        </ul>
      </div>
      <div class="rounded-sm border border-slate-200 bg-white p-3">
        <div class="text-xs uppercase tracking-wide text-slate-500 mb-1">Resources</div>
        <ul class="text-xs space-y-1">
          <li v-for="r in resources?.resources ?? []" :key="r.uri">
            <span class="font-mono">{{ r.uri }}</span>
            <span class="ml-1 text-slate-500">{{ r.description }}</span>
          </li>
          <li v-for="t in resources?.templates ?? []" :key="t.uri_template">
            <span class="font-mono text-slate-500">{{ t.uri_template }}</span>
          </li>
        </ul>
      </div>
      <div class="rounded-sm border border-slate-200 bg-white p-3 mt-3">
        <div class="text-xs uppercase tracking-wide text-slate-500 mb-1">Effective policy</div>
        <pre class="text-xs overflow-x-auto">{{ bf.policy }}</pre>
      </div>
    </section>
  </div>
</template>
