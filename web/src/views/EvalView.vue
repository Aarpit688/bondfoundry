<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api } from "../api";

const runs = ref<string[]>([]);
const latest = ref<any>(null);

onMounted(async () => {
  try {
    const r = await api.get<{ runs: string[] }>("/eval/runs");
    runs.value = r.runs ?? [];
  } catch { /* no eval runs yet */ }
  try {
    latest.value = await api.get<any>("/eval/latest");
  } catch { /* no latest */ }
});
</script>

<template>
  <div class="grid grid-cols-3 gap-6">
    <section class="col-span-2 space-y-4">
      <h2 class="text-sm font-semibold">Latest eval run</h2>
      <div v-if="!latest" class="text-sm text-slate-500">No eval runs yet. Run <code>make eval</code> to populate.</div>
      <div v-else class="space-y-3">
        <div class="rounded-sm border border-slate-200 bg-white p-3 text-sm">
          <div>Run <code>{{ latest.run_id }}</code></div>
          <div>Pass rate <strong>{{ Math.round((latest.pass_rate ?? 0) * 100) }}%</strong> across {{ latest.case_count }} cases.</div>
          <div>Model: {{ latest.model }} · duration {{ latest.duration_s }}s</div>
        </div>
        <div class="grid grid-cols-4 gap-3">
          <div v-for="(s, dim) in latest.by_dimension" :key="dim" class="rounded-sm border border-slate-200 bg-white p-3">
            <div class="text-xs uppercase text-slate-500">{{ dim }}</div>
            <div class="text-lg font-semibold">{{ s.passed }} / {{ s.total }}</div>
            <div class="text-xs text-slate-500">{{ Math.round(s.pass_rate * 100) }}% · mean score {{ s.mean_score.toFixed(2) }}</div>
          </div>
        </div>
      </div>
    </section>
    <aside>
      <h2 class="text-sm font-semibold mb-2">Run history</h2>
      <ul class="text-xs space-y-1">
        <li v-for="r in runs" :key="r"><span class="font-mono">{{ r }}</span></li>
      </ul>
    </aside>
  </div>
</template>
