<script setup lang="ts">
import { ref, onMounted } from 'vue'
type Counts = { total: number; correct: number; missed_search: number; redundant_search: number }
type Version = { id: string; parent: string | null; config: { extra_fields: string[] }; reason?: string; origin?: string; report?: { passed: boolean; training: { before: Counts; after: Counts }; holdout: { before: Counts; after: Counts } } }
const active = ref<Version>()
const versions = ref<Version[]>([])
const redis = ref('未知')
const count = ref(0)
const error = ref('')
const busy = ref(false)
async function api(path: string, body?: object) {
  const response = await fetch('/api/v1/shopping/' + path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {})
  const data = await response.json()
  if (!response.ok) throw new Error(data.detail || '请求失败')
  return data
}
async function refresh() {
  const data = await api('evolution')
  active.value = data.active; versions.value = data.versions; count.value = data.feedback_count; redis.value = data.redis_status
}
async function act(path: string, body: object) {
  busy.value = true; error.value = ''
  try { await api(path, body); await refresh() } catch (e) { error.value = String(e) } finally { busy.value = false }
}
onMounted(() => { refresh().catch(e => error.value = String(e)) })
</script>
<template>
  <details class="evolution"><summary>检索策略学习与版本管理</summary>
    <p>Redis：{{ redis }} · 已确认反馈 {{ count }} 条</p>
    <p>当前版本：{{ active?.id }}；额外检索条件：{{ active?.config.extra_fields.join('、') || '无' }}</p>
    <p>先在联网回答下确认纠错，再生成候选。候选只影响是否重新搜索；评测通过后可手动启用。</p>
    <button :disabled="busy" @click="act('evolution/propose', {})">生成候选并回放评测</button>
    <button :disabled="busy" @click="refresh().catch(e => error = String(e))">刷新</button>
    <button v-if="active?.parent" :disabled="busy" @click="act('evolution/activate', { version: active.parent, rollback: true })">回滚上一版本</button>
    <p v-if="error" role="alert">{{ error }}</p>
    <article v-for="v in versions.filter(v => v.report)" :key="v.id">
      <strong>{{ v.id }}</strong><p>{{ v.reason }} · {{ v.origin === 'qwen_feedback_analysis' ? '千问分析' : '已确认反馈规则归纳' }}</p>
      <p>增加条件：{{ v.config.extra_fields.join('、') }}</p>
      <template v-if="v.report">
        <p v-for="(group, name) in { '反馈案例': v.report.training, '独立保留案例': v.report.holdout }" :key="name">{{ name }}（{{ group.after.total }} 条）：漏搜 {{ group.before.missed_search }} → {{ group.after.missed_search }}；多搜 {{ group.before.redundant_search }} → {{ group.after.redundant_search }}</p>
        <p>{{ v.report.passed ? '评测通过，等待启用' : '评测未通过' }}</p>
        <button v-if="v.parent === active?.id" :disabled="busy || !v.report.passed" @click="act('evolution/activate', { version: v.id })">确认启用</button>
      </template>
    </article>
  </details>
</template>
<style scoped>
.evolution{padding:14px;margin:0 36px;background:#edf5f2;border-radius:10px;font-size:12px;max-height:40vh;overflow:auto}summary{cursor:pointer;color:#187868}button{padding:7px;margin:3px;border:1px solid #aac9be;border-radius:6px;cursor:pointer;background:white}article{padding:10px;border-top:1px solid #ccdcd5}strong{overflow-wrap:anywhere}button:disabled{opacity:.5}
</style>
