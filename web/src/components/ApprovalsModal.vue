<script setup lang="ts">
import { ref } from "vue";
import { useChatStore, type PendingApproval } from "../stores/chat";

const props = defineProps<{ approval: PendingApproval }>();
const emit = defineEmits<{ closed: [] }>();
const chat = useChatStore();
const rationale = ref("");
const busy = ref(false);
const error = ref<string | null>(null);

async function act(action: "approve" | "reject") {
  if (action === "approve" && !rationale.value.trim()) {
    error.value = "Rationale required for approval.";
    return;
  }
  busy.value = true;
  error.value = null;
  try {
    await chat.resolveApproval(props.approval.approval_id, action, rationale.value || "n/a");
    emit("closed");
  } catch (e: any) {
    error.value = String(e.message ?? e);
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="rounded-sm border border-amber-300 bg-amber-50 p-4 space-y-2">
    <div class="flex items-baseline gap-2">
      <span class="font-semibold">Approval needed</span>
      <span class="rounded-sm bg-amber-200 px-1.5 text-xs">{{ approval.tool }}</span>
      <span v-if="approval.envelope?.requires_two_approvers"
            class="rounded-sm bg-red-200 px-1.5 text-xs text-red-900">dual HITL</span>
    </div>
    <div class="text-sm">
      <div class="font-medium">{{ approval.envelope?.policy_violation?.reason }}</div>
      <div class="italic text-slate-700">{{ approval.envelope?.policy_violation?.rule_text }}</div>
      <div class="text-xs text-slate-500">
        source: <code>{{ approval.envelope?.policy_violation?.rule_source }}</code>
      </div>
    </div>
    <textarea
      v-model="rationale"
      class="w-full rounded-sm border border-slate-300 p-2 text-sm"
      placeholder="Rationale (required to approve, recorded in audit log)"
      rows="3"
    />
    <div v-if="error" class="text-sm text-red-600">{{ error }}</div>
    <div class="flex gap-2">
      <button class="rounded-sm bg-bond-600 px-3 py-1 text-white text-sm hover:bg-bond-700 disabled:opacity-40"
              :disabled="busy" @click="act('approve')">
        Approve
      </button>
      <button class="rounded-sm border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-40"
              :disabled="busy" @click="act('reject')">
        Reject
      </button>
    </div>
  </div>
</template>
