<script setup lang="ts">
import { nextTick, ref } from 'vue'
import EvolutionPanel from './components/EvolutionPanel.vue'
import DecisionFeedback from './components/DecisionFeedback.vue'
import CandidateComparison, { type Candidate } from './components/CandidateComparison.vue'

type Source = { id: string; title: string; url: string }
type Message = { id: string; role: string; content: string; sources?: Source[]; candidates?: Candidate[]; checkedAt?: string; runId?: string; decision?: { action: string; reason: string }; cacheStatus?: string }
type Profile = { product?: string; budget?: number; destination?: string; days?: number; priority?: string }
type StreamEvent = { type: string; message?: string; final?: string; profile?: Profile; sources?: Source[]; candidates?: Candidate[]; checked_at?: string; run_id?: string; decision?: { action: string; reason: string }; cache_status?: string }
const mode = ref<'demo' | 'live'>('demo')
const threadId = ref(crypto.randomUUID())
const query = ref('')
const loading = ref(false)
const error = ref('')
const profile = ref<Profile>({})
const progress = ref<string[]>([])
const list = ref<HTMLElement | null>(null)
const welcome = (): Message => ({ id: crypto.randomUUID(), role: 'assistant', content: '你好！想买什么商品？告诉我预算和国内收货地。你可以随时修改预算、到货时间或售后偏好。' })
const messages = ref<Message[]>([welcome()])
const starters = [
  { title: '数码产品', text: '想买耳机，预算 1500 元，寄到中国上海' },
  { title: '鞋服穿搭', text: '想买跑鞋，预算 1000 元，寄到中国北京' },
  { title: '户外装备', text: '想买帐篷，预算 2000 元，寄到中国杭州' },
]
const followups = ['两周内到', '更重视退货', '预算改成 1000 元', '取消时限，价格优先']
const reset = () => {
  if (loading.value) return
  threadId.value = crypto.randomUUID()
  messages.value = [welcome()]
  profile.value = {}
  progress.value = []
  error.value = ''
  query.value = ''
}
const scroll = async () => { await nextTick(); list.value?.scrollTo({ top: list.value.scrollHeight, behavior: 'smooth' }) }
const safeUrl = (url: string) => {
  try { const parsed = new URL(url); return ['https:', 'http:'].includes(parsed.protocol) ? parsed.href : '' } catch { return '' }
}
async function send() {
  if (loading.value || !query.value.trim()) return
  const text = query.value.trim()
  query.value = ''
  loading.value = true
  error.value = ''
  progress.value = []
  messages.value.push({ id: crypto.randomUUID(), role: 'user', content: text })
  await scroll()
  let receivedFinal = false
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 180000)
  try {
    const response = await fetch('/api/v1/shopping/stream', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: controller.signal,
      body: JSON.stringify({ query: text, thread_id: threadId.value, mode: mode.value }),
    })
    if (!response.ok || !response.body) throw new Error(`请求失败（${response.status}），请确认后端已启动。`)
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    const consume = (frame: string) => {
      const data = frame.split('\n').filter(line => line.startsWith('data:')).map(line => line.slice(5).trim()).join('\n')
      if (!data) return
      const event = JSON.parse(data) as StreamEvent
      if (event.type === 'error') throw new Error(event.message || '请求失败')
      if (event.type === 'phase' || event.type === 'status') progress.value.push(event.message || '')
      if (event.type === 'final') {
        receivedFinal = true
        profile.value = event.profile || {}
        messages.value.push({ id: crypto.randomUUID(), role: 'assistant', content: event.final || '', sources: event.sources, candidates: event.candidates, checkedAt: event.checked_at, runId: event.run_id, decision: event.decision, cacheStatus: event.cache_status })
      }
    }
    while (true) {
      const { done, value } = await reader.read()
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true })
      const frames = buffer.split('\n\n')
      buffer = frames.pop() || ''
      frames.forEach(consume)
      await scroll()
      if (done) { if (buffer.trim()) consume(buffer); break }
    }
    if (!receivedFinal) throw new Error('连接中断，尚未收到完整结果，请重试。')
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : '请求失败'
    query.value = text
  } finally {
    window.clearTimeout(timeout)
    loading.value = false
    await nextTick()
    const latest = list.value?.querySelector('.message:last-of-type')
    if (receivedFinal && latest && list.value) {
      list.value.scrollTo({ top: list.value.scrollTop + latest.getBoundingClientRect().top - list.value.getBoundingClientRect().top - 12, behavior: 'smooth' })
    } else await scroll()
  }
}
</script>

<template>
  <div class="shopping-app">
    <aside>
      <div class="brand">SHOPWISE <span>购物顾问</span></div>
      <p class="muted">从购买需求，到有依据的选择。</p>
      <button class="primary" :disabled="loading" @click="reset">＋ 新建购物会话</button>
      <label class="mode-label" for="mode">体验模式</label>
      <select id="mode" v-model="mode" :disabled="loading" @change="reset">
        <option value="demo">演示模式 · 无需密钥</option>
        <option value="live">联网模式 · 模型 + 搜索</option>
      </select>
      <p class="notice">{{ mode === 'demo' ? '仅有耳机、跑鞋、帐篷三组虚构案例，用来体验追问、计算和方案调整。' : '可自由描述商品品类。千问理解需求并联网搜索；卡片只采用商品页可核实的信息。需要百炼密钥。' }}</p>
      <h3>当前购买需求</h3>
      <dl>
        <dt>商品</dt><dd>{{ profile.product || '等待补充' }}</dd>
        <dt>总预算</dt><dd>{{ profile.budget ? `¥${profile.budget}` : '等待补充' }}</dd>
        <dt>收货地</dt><dd>{{ profile.destination || '等待补充' }}</dd>
        <dt>到货时限</dt><dd>{{ profile.days ? `${profile.days} 天` : '未限制' }}</dd>
        <dt>优先考虑</dt><dd>{{ profile.priority || '综合' }}</dd>
      </dl>
      <p class="muted small">DeepResearch · 互动购物工作流</p>
    </aside>
    <main>
      <header><div><h1>国内购物决策 Agent</h1><p>聊需求 · 查资料 · 比方案 · 随时调整</p></div><span class="badge">{{ mode === 'demo' ? '演示数据' : '联网检索' }}</span></header>
      <EvolutionPanel />
      <section ref="list" class="conversation" aria-live="polite">
        <div v-if="messages.length === 1" class="starters">
          <h2>这次，想买点什么？</h2>
          <p>从一个需求开始，剩下的条件我们一起补齐。</p>
          <div class="starter-grid"><button v-for="item in starters" :key="item.title" @click="query = item.text"><strong>{{ item.title }}</strong><span>{{ item.text }}</span></button></div>
        </div>
        <article v-for="message in messages" :key="message.id" :class="['message', message.role]">
          <div class="author">{{ message.role === 'user' ? '你' : '购物顾问' }}</div>
          <template v-if="message.candidates?.length">
            <CandidateComparison :candidates="message.candidates" :demo="mode === 'demo'" />
            <details class="full-answer"><summary>查看完整分析与品类核查</summary><div class="content">{{ message.content }}</div></details>
          </template>
          <div v-else class="content">{{ message.content }}</div>
          <div v-if="message.sources?.length" class="sources"><strong>参考来源</strong><a v-for="source in message.sources" :key="source.id" :href="safeUrl(source.url)" target="_blank" rel="noopener noreferrer">[{{ source.id }}] {{ source.title }}</a></div>
          <p v-if="message.checkedAt" class="small muted">{{ mode === 'demo' ? '演示生成时间' : '检索时间' }}：{{ new Date(message.checkedAt).toLocaleString() }}</p>
          <p v-if="message.decision" class="small muted">检索决策：{{ message.decision.action === 'search' ? '重新搜索' : '复用候选' }} · {{ message.decision.reason }} · 资料读取：{{ message.cacheStatus }}</p>
          <DecisionFeedback v-if="mode === 'live' && message.runId && message.decision" :run-id="message.runId" :thread-id="threadId" />
        </article>
        <div v-if="loading" class="progress" role="status">处理中…<div v-for="(step, index) in progress" :key="index">✓ {{ step }}</div></div>
      </section>
      <footer>
        <div v-if="profile.product" class="followups"><button v-for="text in followups" :key="text" :disabled="loading" @click="query = text">{{ text }}</button></div>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <form @submit.prevent="send"><textarea v-model="query" aria-label="购买需求" :disabled="loading" maxlength="4000" placeholder="例如：想买跑鞋，预算 1000 元，寄到中国上海…" @keydown.enter.exact.prevent="send" /><button class="primary" :disabled="loading || !query.trim()">{{ loading ? '处理中…' : '发送' }}</button></form>
        <p class="muted small">Enter 发送 · Shift + Enter 换行 · 修改偏好后会重新比较方案</p>
      </footer>
    </main>
  </div>
</template>

<style scoped>
.shopping-app{display:flex;height:100dvh;background:#f7f8fa;color:#243244;font-family:Inter,system-ui,sans-serif}aside{width:280px;flex-shrink:0;padding:30px 22px;background:#fff;border-right:1px solid #e5e9ef;overflow:auto}.brand{font-size:15px;font-weight:800;letter-spacing:1px;color:#1b7667}.brand span{display:block;font-size:25px;letter-spacing:0;margin-top:8px}.muted{color:#758191}.small{font-size:12px}.primary{background:#187868;color:white;border:0;border-radius:10px;padding:12px 18px;font-weight:600;cursor:pointer}aside .primary{width:100%;margin:16px 0}.mode-label{display:block;margin:15px 0 8px;font-size:13px}select{width:100%;padding:10px;border:1px solid #dbe2e8;border-radius:8px;background:white;color:#243244}.notice{background:#f0f6f4;padding:12px;font-size:13px;line-height:1.7;border-radius:9px}h3{font-size:14px;margin-top:28px}dl{display:grid;grid-template-columns:80px 1fr;gap:14px;font-size:13px}dt{color:#758191}dd{margin:0;overflow-wrap:anywhere}main{display:flex;flex:1;min-width:0;flex-direction:column}header{padding:22px 36px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #e5e9ef;background:#fff}h1{font-size:21px;margin:0}header p{font-size:13px;color:#758191;margin:6px 0 0}.badge{padding:6px 12px;border-radius:20px;background:#e9f4ef;color:#187868;font-size:12px}.conversation{flex:1;overflow:auto;padding:28px 36px}.starters{max-width:900px;margin:0 auto 30px}.starters h2{font-size:28px}.starters p{color:#758191}.starter-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.starter-grid button{background:white;border:1px solid #e1e7ec;padding:18px;border-radius:12px;text-align:left;cursor:pointer}.starter-grid strong,.starter-grid span{display:block}.starter-grid strong{color:#187868;margin-bottom:12px}.starter-grid span{font-size:13px;line-height:1.7;color:#657185}.message{max-width:900px;margin:0 auto 20px}.author{font-size:12px;color:#758191;margin-bottom:7px}.content{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.8;font-size:14px;padding:20px;border-radius:14px;background:white;border:1px solid #e6ebef}.user .content{background:#e8f3ef;border-color:#dbece5}.sources{display:flex;flex-direction:column;gap:8px;padding:14px;font-size:13px}.sources a{color:#167967;overflow-wrap:anywhere}.progress{font-size:13px;color:#187868;line-height:1.9;max-width:900px;margin:auto}footer{padding:16px 36px;background:#fff;border-top:1px solid #e5e9ef}form{display:flex;gap:12px}textarea{flex:1;resize:vertical;min-height:60px;max-height:160px;padding:12px;border:1px solid #dbe2e8;border-radius:10px;font:inherit;font-size:14px}button:disabled{opacity:.5;cursor:wait}.followups{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}.followups button{border:1px solid #dbe2e8;background:white;border-radius:20px;padding:6px 12px;color:#405367;cursor:pointer}.error{color:#b43838;font-size:13px}@media(max-width:800px){aside{width:220px;padding:20px 14px}.starter-grid{grid-template-columns:1fr}header,.conversation,footer{padding:18px}}@media(max-width:600px){.shopping-app{height:auto;min-height:100dvh;flex-direction:column}aside{width:auto;border-right:0;border-bottom:1px solid #e5e9ef}aside dl,aside h3,aside>.small{display:none}main{min-height:75dvh}.conversation{max-height:65dvh}.brand span{display:inline;font-size:18px;margin-left:8px}header{gap:10px}h1{font-size:18px}}
.full-answer{margin-top:14px}.full-answer summary{cursor:pointer;color:#187868;font-size:13px;padding:10px 0}.full-answer .content{margin-top:6px}
</style>
