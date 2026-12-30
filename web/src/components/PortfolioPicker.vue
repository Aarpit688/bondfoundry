<script setup lang="ts">
import { computed } from "vue";
import { useBondFoundryStore } from "../stores/bondfoundry";

const props = defineProps<{ modelValue: string[] }>();
const emit = defineEmits<{ "update:modelValue": [string[]] }>();
const bf = useBondFoundryStore();

const portfolios = computed(() => bf.portfolios ?? []);

function toggle(id: string) {
  const cur = new Set(props.modelValue);
  if (cur.has(id)) cur.delete(id);
  else cur.add(id);
  emit("update:modelValue", [...cur]);
}
</script>

<template>
  <div>
    <div class="text-xs uppercase tracking-wide text-slate-500 mb-1">Portfolios</div>
    <div v-if="!portfolios.length" class="text-sm text-slate-400">No portfolios visible.</div>
    <ul class="space-y-1">
      <li v-for="p in portfolios" :key="p.id" class="text-sm">
        <label class="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            :checked="modelValue.includes(p.id)"
            @change="toggle(p.id)"
            class="rounded-sm"
          />
          <span>
            <span class="font-medium">{{ p.id }}</span>
            <span class="ml-2 text-xs text-slate-400">{{ p.base_ccy }} · {{ p.role }}</span>
          </span>
        </label>
      </li>
    </ul>
  </div>
</template>
