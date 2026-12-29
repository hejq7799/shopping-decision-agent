<script setup lang="ts">
export interface Candidate {
  source_id?: string; url?: string; title: string; seller?: string
  price?: number | null; currency?: string | null
  shipping_cost?: number | null
  known_cost_cny?: number | null; total_cny?: number | null
  budget_status?: string; time_status?: string; status?: string
  delivery_days?: number | null; shipping_to_destination?: boolean | null
  return_policy?: string | null; issues?: string[]; exclusions?: string[]
  recommended?: boolean; decision_reason?: string; note?: string
}
defineProps<{ candidates: Candidate[]; demo: boolean }>()
const money = (value: number | null | undefined, currency = 'CNY') =>
  value == null ? '待核实' : `${currency === 'CNY' ? '¥' : currency + ' '}${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
const status = (item: Candidate) => item.exclusions?.length ? '不符合' : item.recommended ? '本轮首选' : item.status || '待核实'
const tone = (item: Candidate) => item.exclusions?.length ? 'excluded' : item.recommended ? 'recommended' : status(item) === '可选' ? 'eligible' : 'pending'
const safeUrl = (url?: string) => {
  try { const parsed = new URL(url || ''); return ['https:', 'http:'].includes(parsed.protocol) ? parsed.href : '' } catch { return '' }
}
const missingFees = (item: Candidate, demo: boolean) => [
  item.price == null || !item.currency ? '商品价或币种' : '',
  !demo && item.currency && item.currency !== 'CNY' ? '人民币报价' : '',
  item.shipping_cost == null ? '运费' : '',
].filter(Boolean)
</script>

<template>
  <section class="comparison" aria-label="候选商品决策对比">
    <div class="comparison-heading"><strong>本轮方案对比</strong><span>{{ candidates.length }} 个候选</span></div>
    <p class="data-note">{{ demo ? '虚构案例数据 · 价格、费用及配送条件仅用于演示。' : '商品页资料 · 费用和配送资格以商家结算页为准。' }}</p>
    <p v-if="!candidates.some(item => item.recommended)" class="no-choice">本轮暂无已确认的首选，请查看各方案的排除原因和待核实项。</p>
    <div class="candidate-grid">
      <section v-for="(item, index) in candidates" :key="item.source_id || item.url || index" :class="['candidate-card', tone(item)]">
        <div class="card-heading"><span class="status">{{ status(item) }}</span><span class="source-id">{{ item.source_id }}</span></div>
        <h3>{{ item.title }}</h3>
        <p v-if="item.seller" class="seller">{{ item.seller }}</p>
        <p class="reason">{{ item.decision_reason || (item.exclusions?.length ? '存在不满足当前条件的项目。' : '商品资料尚不足以确认满足全部购买条件。') }}</p>
        <div class="total"><span>到手价</span><strong>{{ money(item.total_cny) }}</strong></div>
        <dl class="costs">
          <dt>商品价</dt><dd>{{ money(item.price, item.currency || '') }}</dd>
          <dt>运费</dt><dd>{{ money(item.shipping_cost, demo ? 'CNY' : item.currency || '') }}</dd>
          <dt>已知费用</dt><dd>{{ money(item.known_cost_cny) }}</dd>
        </dl>
        <p v-if="missingFees(item, demo).length" class="missing">待确认费用：{{ missingFees(item, demo).join('、') }}。已知费用不代表最终到手价。</p>
        <dl class="conditions">
          <dt>预算</dt><dd>{{ item.budget_status || '待核实' }}</dd>
          <dt>配送资格</dt><dd>{{ item.shipping_to_destination === true ? '资料显示可配送' : item.shipping_to_destination === false ? '不配送到收货地' : '待核实' }}</dd>
          <dt>到货时间</dt><dd>{{ item.delivery_days != null ? `${item.delivery_days} 天 · ` : '待核实 · ' }}{{ item.time_status || '待核实' }}</dd>
          <dt>退货</dt><dd>{{ item.return_policy || '待核实' }}</dd>
        </dl>
        <div v-if="item.exclusions?.length" class="explanation failure"><strong>为什么不符合</strong><ul><li v-for="reason in item.exclusions" :key="reason">{{ reason }}</li></ul></div>
        <div v-if="item.issues?.length" class="explanation uncertainty"><strong>还需要核实</strong><ul><li v-for="issue in item.issues" :key="issue">{{ issue }}</li></ul></div>
        <p v-if="item.note" class="note">{{ item.note }}</p>
        <div class="source">
          <span v-if="demo">资料来源：本地虚构案例 [{{ item.source_id }}]</span>
          <a v-else-if="safeUrl(item.url)" :href="safeUrl(item.url)" target="_blank" rel="noopener noreferrer">[{{ item.source_id }}] 查看原商品页 ↗</a>
          <span v-else>暂无可访问的来源链接</span>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.comparison{margin-top:12px}.comparison-heading{display:flex;justify-content:space-between;gap:12px;font-size:15px}.comparison-heading span,.data-note{font-size:12px;color:#647386}.data-note{line-height:1.6}.no-choice{background:#fff5df;color:#7d590d;padding:12px;border-radius:10px;font-size:13px;line-height:1.6}.candidate-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}.candidate-card{min-width:0;background:#fff;border:1px solid #dfe6ec;border-radius:14px;padding:18px;overflow-wrap:anywhere;font-size:13px}.recommended{border:2px solid #187868;background:#f9fdfb;padding:17px}.card-heading{display:flex;justify-content:space-between;align-items:center;gap:8px}.status{padding:4px 9px;border-radius:20px;font-size:12px;background:#edf1f5;color:#45576b}.recommended .status{background:#187868;color:#fff}.pending .status{background:#fff0d0;color:#805b10}.excluded .status{background:#fce9e7;color:#a8332b}.source-id,.seller{color:#647386;font-size:12px}h3{font-size:16px;margin:14px 0 6px;line-height:1.5}.seller{margin:0}.reason{line-height:1.7;color:#42566b}.total{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px 0;border-top:1px solid #edf0f3}.total strong{font-size:22px;color:#187868}.costs,.conditions{display:grid;grid-template-columns:85px minmax(0,1fr);gap:9px;margin:8px 0;line-height:1.6}dt{color:#647386}dd{margin:0;text-align:right}.conditions{border-top:1px solid #edf0f3;padding-top:14px;margin-top:14px}.missing,.uncertainty{color:#805b10;background:#fff8e9}.missing{padding:10px;border-radius:8px;font-size:12px;line-height:1.6}.explanation{padding:11px;border-radius:8px;margin-top:12px;font-size:12px;line-height:1.6}.failure{background:#fff1ef;color:#a8332b}ul{margin:6px 0 0;padding-left:18px}.note{color:#647386;font-size:12px;line-height:1.6}.source{border-top:1px solid #edf0f3;padding-top:12px;margin-top:14px;font-size:12px;color:#647386}.source a{color:#187868}.status,.source a{font-weight:600}@media(max-width:900px){.candidate-grid{grid-template-columns:1fr}}
</style>
