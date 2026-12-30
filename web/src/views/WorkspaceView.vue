<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import ChatPanel from "../components/ChatPanel.vue";
import PortfolioPicker from "../components/PortfolioPicker.vue";
import PolicyBanner from "../components/PolicyBanner.vue";
import ApprovalsModal from "../components/ApprovalsModal.vue";
import { useBondFoundryStore } from "../stores/bondfoundry";
import { useChatStore } from "../stores/chat";

const bf = useBondFoundryStore();
const chat = useChatStore();

const selectedPortfolios = ref<string[]>([]);
const primaryPortfolio = computed(() => selectedPortfolios.value[0] ?? null);

onMounted(async () => {
  if (!bf.portfolios.length) await bf.refreshAll();
  if (bf.portfolios.length && !selectedPortfolios.value.length) {
    selectedPortfolios.value = [bf.portfolios[0].id];
  }
});

watch(primaryPortfolio, async (id) => {
  if (id) await bf.loadPositions(id);
});

const positions = computed(() => primaryPortfolio.value ? (bf.positions[primaryPortfolio.value] ?? []) : []);
</script>

<template>
  <div class="grid grid-cols-12 gap-4">
    <aside class="col-span-3 space-y-4">
      <div class="rounded-sm border border-slate-200 bg-white p-3">
        <div class="text-xs uppercase tracking-wide text-slate-500 mb-1">KPIs</div>
        <pre class="text-xs overflow-x-auto">{{ bf.status }}</pre>
      </div>
      <div class="rounded-sm border border-slate-200 bg-white p-3">
        <PortfolioPicker v-model="selectedPortfolios" />
      </div>
      <PolicyBanner :portfolio-id="primaryPortfolio" />
      <div v-if="primaryPortfolio" class="rounded-sm border border-slate-200 bg-white p-3">
        <div class="text-xs uppercase tracking-wide text-slate-500 mb-1">Positions ({{ primaryPortfolio }})</div>
        <div v-if="!positions.length" class="text-xs text-slate-400">none</div>
        <table v-else class="w-full text-xs">
          <thead><tr class="text-left text-slate-500"><th>ISIN</th><th>Qty</th><th>As of</th></tr></thead>
          <tbody>
            <tr v-for="p in positions" :key="`${p.isin}-${p.as_of}`">
              <td>{{ p.isin }}</td><td>{{ p.quantity }}</td><td>{{ p.as_of }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </aside>
    <section class="col-span-6">
      <ChatPanel :portfolio-ids="selectedPortfolios" />
    </section>
    <aside class="col-span-3 space-y-3">
      <h2 class="text-sm font-semibold">Pending approvals</h2>
      <div v-if="!chat.pending.length" class="text-sm text-slate-500">No actions pending human approval.</div>
      <ApprovalsModal
        v-for="a in chat.pending"
        :key="a.approval_id"
        :approval="a"
        @closed="() => {}"
      />
    </aside>
  </div>
</template>
