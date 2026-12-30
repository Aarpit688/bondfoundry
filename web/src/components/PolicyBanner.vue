<script setup lang="ts">
import { computed } from "vue";
import { useBondFoundryStore } from "../stores/bondfoundry";

const props = defineProps<{ portfolioId: string | null }>();
const bf = useBondFoundryStore();

const effective = computed(() => {
  const p = bf.policy;
  if (!p) return null;
  const mat = props.portfolioId && p.portfolio_materiality_overrides?.[props.portfolioId];
  const rat = props.portfolioId && p.portfolio_rationale_overrides?.[props.portfolioId];
  return {
    materiality: mat ?? p.materiality_usd,
    rationale: rat ?? p.require_rationale_above_usd,
    override: !!mat || !!rat,
  };
});
</script>

<template>
  <div v-if="effective" class="rounded-sm border border-bond-100 bg-bond-50 px-3 py-2 text-xs">
    <div class="font-semibold text-bond-700">Active policy</div>
    <div>
      Materiality: <span class="font-mono">${{ effective.materiality }}</span>
      · Rationale required above: <span class="font-mono">${{ effective.rationale }}</span>
      <span v-if="effective.override" class="ml-2 inline-block rounded-sm bg-bond-100 px-1.5 text-bond-700">portfolio override</span>
    </div>
  </div>
</template>
