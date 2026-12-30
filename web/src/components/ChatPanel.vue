<script setup lang="ts">
import { ref, nextTick, computed, watch } from "vue";
import { useChatStore } from "../stores/chat";
import ToolTrace from "./ToolTrace.vue";

const chat = useChatStore();
const props = defineProps<{ portfolioIds: string[] }>();

const input = ref("");
const scroller = ref<HTMLElement | null>(null);

const messages = computed(() => chat.messages.filter(m => m.role === "user" || (m.role === "assistant" && m.text)));
const trace = computed(() => chat.messages.filter(m => m.role === "tool_use" || m.role === "tool_result"));

async function send() {
  const t = input.value.trim();
  if (!t) return;
  input.value = "";
  await chat.send(t, props.portfolioIds);
}

watch(() => chat.messages.length, async () => {
  await nextTick();
  scroller.value?.scrollTo({ top: scroller.value.scrollHeight });
});
</script>

<template>
  <div class="flex flex-col h-[70vh] rounded-sm border border-slate-200 bg-white">
    <div ref="scroller" class="flex-1 overflow-y-auto p-4 space-y-3">
      <div v-for="(m, i) in messages" :key="i" class="flex" :class="m.role === 'user' ? 'justify-end' : ''">
        <div
          class="max-w-[80%] rounded-lg px-3 py-2 text-sm whitespace-pre-wrap"
          :class="m.role === 'user' ? 'bg-bond-600 text-white' : 'bg-slate-100 text-slate-900'"
        >{{ m.text }}</div>
      </div>
      <ToolTrace v-if="trace.length" :messages="trace" />
      <div v-if="chat.inflight" class="text-sm text-slate-500 animate-pulse">…thinking</div>
      <div v-if="chat.lastError" class="text-sm text-red-600">{{ chat.lastError }}</div>
    </div>
    <form class="flex gap-2 border-t border-slate-200 p-3" @submit.prevent="send">
      <textarea
        v-model="input"
        rows="2"
        placeholder="Ask the Bond Quant Analyst (Cmd-Enter to send)"
        class="flex-1 rounded-sm border border-slate-300 p-2 text-sm"
        @keydown.meta.enter.prevent="send"
        @keydown.ctrl.enter.prevent="send"
      />
      <button class="self-end rounded-sm bg-bond-600 px-4 py-2 text-white text-sm hover:bg-bond-700 disabled:opacity-40"
              :disabled="chat.inflight || !input.trim()">
        Send
      </button>
    </form>
  </div>
</template>
