<script setup lang="ts">
import { ref } from 'vue'
const props = defineProps<{ runId: string; threadId: string }>()
const text = ref('')
const kind = ref('correction')
const expected = ref('search')
const status = ref('')
const busy = ref(false)
async function analyze() {
  busy.value = true; status.value = ''
  try {
    const r = await fetch('/api/v1/shopping/feedback/draft', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ run_id: props.runId, thread_id: props.threadId, text: text.value }) })
    const data = await r.json()
    if (!r.ok) throw new Error(data.detail || '分析失败')
    kind.value = data.kind; expected.value = data.expected
    status.value = '千问建议（尚未保存，请核对后确认）：' + data.reason
  } catch (e) { status.value = String(e) } finally { busy.value = false }
}
async function submit() {
  busy.value = true; status.value = ''
  try {
    const r = await fetch('/api/v1/shopping/feedback', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ run_id: props.runId, thread_id: props.threadId, mode: 'live', text: text.value, kind: kind.value, expected: expected.value }) })
    const data = await r.json()
    if (!r.ok) throw new Error(data.detail || '保存失败')
    status.value = '反馈已确认，可在策略管理中生成候选。此反馈不修改当前购买需求；需要调整条件请继续发送消息。'
  } catch (e) { status.value = String(e) } finally { busy.value = false }
}
</script>
<template>
  <details class="feedback"><summary>商品不符合要求／纠正检索决策</summary>
    <p>先在对话中说明条件，若仍复用了不合适的候选，再提交纠错。新需求请选“我改变了需求”。</p>
    <select v-model="kind" aria-label="反馈类型"><option value="correction">Agent 漏掉了已有要求</option><option value="change">我改变了需求</option></select>
    <select v-model="expected" aria-label="预期动作"><option value="search">应重新搜索</option><option value="reuse">应复用并重新比较</option></select>
    <input v-model="text" maxlength="2000" aria-label="纠正说明" placeholder="说明遗漏的要求，例如：我刚才说了要有线耳机" />
    <button :disabled="busy || !text.trim()" @click="analyze">千问分析反馈</button>
    <button :disabled="busy || !text.trim()" @click="submit">确认此反馈</button><p role="status">{{ status }}</p>
  </details>
</template>
<style scoped>
.feedback{padding:12px;background:#f0f5f3;font-size:12px;border-radius:8px}summary{cursor:pointer}select,input{margin:6px;padding:8px;max-width:100%}input{width:70%}button{padding:8px;cursor:pointer}
</style>
