<template>
  <section class="page" data-testid="concentration-workbench">
    <header class="page-head">
      <div>
        <h2>浓度核验 → 赤潮初筛值班台</h2>
        <p class="page-desc">
          录入营养盐读数时先做单位核验并生成回执；回执里的浓度版本同步到赤潮初筛，
          值班员可直接核对样本版本、阈值判断和上一轮未返回受理的处理结果。
        </p>
      </div>
    </header>

    <!-- 1. 录入 + 单位核验 -->
    <section class="panel" data-testid="review-panel">
      <h3>① 营养盐浓度单位核验</h3>
      <form class="review-form" @submit.prevent="submitReview">
        <label class="field">
          <span>监测站点</span>
          <input v-model="form.station" data-testid="review-station" placeholder="如：黄海站" />
        </label>
        <label class="field">
          <span>样本号（已有样本可填）</span>
          <input v-model="form.sampleId" data-testid="review-sample-id" placeholder="留空则新建样本" />
        </label>
        <label class="field">
          <span>批号</span>
          <input v-model="form.batchNo" data-testid="review-batch-no" placeholder="留空自动生成" />
        </label>
        <div class="reading-grid">
          <p v-for="analyte in ANALYTES" :key="analyte" class="reading-row">
            <span class="reading-label">{{ analyte }}</span>
            <input
              v-model="form.readings[analyte].concentration"
              :data-testid="`reading-${analyte}-value`"
              placeholder="浓度"
            />
            <select v-model="form.readings[analyte].unit" :data-testid="`reading-${analyte}-unit`">
              <option value="">选择单位</option>
              <option value="μg/L">μg/L</option>
              <option value="mg/L">mg/L</option>
            </select>
          </p>
        </div>
        <div class="page-actions">
          <button class="btn primary" data-testid="submit-review" type="submit" :disabled="busy">
            {{ busy ? '核验中…' : '核验并生成回执' }}
          </button>
        </div>
      </form>

      <p v-if="reviewError" class="error-text" data-testid="review-error">
        {{ reviewError }}
        <span v-if="lastBatchNo">（本次批号 {{ lastBatchNo }} 已保留，可修正后用同一批号重试）</span>
      </p>

      <article v-if="receipt" class="receipt" data-testid="review-receipt">
        <header>
          <strong>浓度核验回执 {{ receipt.receipt_no }}</strong>
          <span class="muted">批号 {{ receipt.batch_no }} · 样本 {{ receipt.sample_id }} · {{ receipt.verified_at }}</span>
        </header>
        <p class="muted" data-testid="receipt-summary">{{ receipt.summary }}</p>
        <table class="data-table">
          <thead>
            <tr>
              <th>指标</th><th>原文</th><th>版本</th>
              <th>归一后（mg/L）</th><th>阈值（mg/L）</th><th>阈值判断</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="version in receipt.versions" :key="version.version_id" :data-testid="`receipt-version-${version.version_id}`">
              <td>{{ version.analyte }}</td>
              <td>{{ version.concentration }} {{ version.unit }}</td>
              <td>{{ version.version_id }}</td>
              <td>{{ version.normalized_mg_l }}</td>
              <td>{{ version.threshold_mg_l }}</td>
              <td :class="version.exceeds_threshold ? 'text-danger' : 'text-ok'">
                {{ version.threshold_judgement }}
              </td>
            </tr>
          </tbody>
        </table>
        <div class="page-actions">
          <button class="btn primary" data-testid="sync-to-screening" type="button" :disabled="busy" @click="submitScreening">
            同步到赤潮预警初筛
          </button>
        </div>
      </article>
    </section>

    <!-- 2. 初筛结果 -->
    <section v-if="screening" class="panel" data-testid="screening-panel">
      <h3>② 赤潮预警初筛结果</h3>
      <p class="muted" data-testid="screening-message">{{ screening.message }}（批号 {{ screening.batch_no }}）</p>
      <article v-if="screening.acceptance" class="acceptance" :data-testid="`acceptance-${screening.acceptance.acceptance_no}`">
        <header class="acceptance-head">
          <strong>受理 {{ screening.acceptance.acceptance_no }}</strong>
          <span class="badge" :class="screening.acceptance.requires_review ? 'badge-danger' : 'badge-ok'">
            {{ screening.acceptance.status }}
          </span>
          <span v-if="screening.duplicate" class="badge badge-ok" data-testid="screening-duplicate">已存在受理，未新增</span>
        </header>
        <dl class="detail-grid">
          <dt>样本 / 指标</dt><dd>{{ screening.acceptance.sample_id }} / {{ screening.acceptance.analyte }}</dd>
          <dt>唯一浓度版本</dt><dd data-testid="acceptance-version">{{ screening.acceptance.version_id }}</dd>
          <dt>采用浓度</dt>
          <dd data-testid="acceptance-concentration">{{ screening.acceptance.concentration }} {{ screening.acceptance.unit }}</dd>
          <dt>归一后 / 阈值</dt>
          <dd>{{ screening.acceptance.normalized_mg_l }} / {{ screening.acceptance.threshold_mg_l }} mg/L</dd>
          <dt>是否达到新增预警</dt>
          <dd :class="screening.acceptance.exceeds_threshold ? 'text-danger' : 'text-ok'" data-testid="acceptance-exceeds">
            {{ screening.acceptance.exceeds_threshold ? '是' : '否' }} · {{ screening.acceptance.decision }}
          </dd>
          <dt>阈值判断</dt><dd>{{ screening.acceptance.threshold_judgement }}</dd>
          <dt>能否沿前次受理发布</dt>
          <dd :class="screening.acceptance.can_continue ? 'text-ok' : 'text-danger'" data-testid="acceptance-release">
            {{ screening.acceptance.release_guidance }}
          </dd>
        </dl>
      </article>
    </section>

    <!-- 3. 值班台 -->
    <section class="panel" data-testid="duty-desk-panel">
      <h3>③ 赤潮值班台：核对样本版本</h3>
      <form class="filter-bar" @submit.prevent="loadDesk">
        <label class="filter-item">
          <span>营养盐样本号</span>
          <input v-model="deskSampleId" data-testid="desk-sample-id" placeholder="如：7" />
        </label>
        <button class="btn primary" data-testid="load-duty-desk" type="submit">加载样本版本</button>
        <button class="btn ghost" type="button" @click="loadDeskFor(receipt?.sample_id)">查看回执样本</button>
      </form>

      <p v-if="deskError" class="error-text" data-testid="desk-error">{{ deskError }}</p>

      <template v-if="desk">
        <div class="stat-row">
          <article class="stat-card">
            <span class="stat-label">有效待处理版本</span>
            <strong class="stat-value" data-testid="desk-pending-count">{{ desk.valid_pending_version_count }}</strong>
          </article>
          <article class="stat-card">
            <span class="stat-label">能否继续确认</span>
            <strong class="stat-value" :class="desk.can_continue_confirm ? 'text-ok' : 'text-danger'" data-testid="desk-can-continue">
              {{ desk.can_continue_confirm ? '可以' : '需重核' }}
            </strong>
          </article>
          <article class="stat-card">
            <span class="stat-label">本次采用浓度</span>
            <strong class="stat-value" data-testid="desk-adopted">
              {{ desk.adopted_concentration ? `${desk.adopted_concentration.concentration} ${desk.adopted_concentration.unit}` : '—' }}
            </strong>
          </article>
        </div>
        <p class="muted" data-testid="desk-review-reason">{{ desk.review_reason }}</p>

        <h4>样本浓度版本</h4>
        <table class="data-table">
          <thead>
            <tr><th>版本</th><th>指标</th><th>原文</th><th>归一（mg/L）</th><th>是否超阈值</th><th>状态</th><th>受理</th></tr>
          </thead>
          <tbody>
            <tr v-for="version in desk.versions" :key="version.version_id" :data-testid="`desk-version-${version.version_id}`">
              <td>{{ version.version_id }}</td>
              <td>{{ version.analyte }}</td>
              <td>{{ version.concentration }} {{ version.unit }}</td>
              <td>{{ version.normalized_mg_l }}</td>
              <td :class="version.exceeds_threshold ? 'text-danger' : 'text-ok'">{{ version.exceeds_threshold ? '是' : '否' }}</td>
              <td>{{ version.state }}</td>
              <td>{{ version.screening_acceptance_no || '—' }}</td>
            </tr>
          </tbody>
        </table>

        <h4>预警受理</h4>
        <table class="data-table">
          <thead>
            <tr><th>受理号</th><th>版本</th><th>采用浓度</th><th>状态</th><th>已返回</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in desk.acceptances" :key="item.acceptance_no" :data-testid="`desk-acceptance-${item.acceptance_no}`">
              <td>{{ item.acceptance_no }}</td>
              <td>{{ item.version_id }}</td>
              <td>{{ item.concentration }} {{ item.unit }} → {{ item.normalized_mg_l }} mg/L</td>
              <td>{{ item.status }}</td>
              <td>{{ item.returned ? '是' : '否' }}</td>
              <td class="row-actions">
                <button class="link" type="button" :data-testid="`view-processing-${item.acceptance_no}`" @click="viewProcessing(item.acceptance_no)">
                  原处理结果
                </button>
                <button class="link" type="button" :data-testid="`confirm-${item.acceptance_no}`" @click="confirm(item.acceptance_no)">
                  值班确认
                </button>
              </td>
            </tr>
            <tr v-if="!desk.acceptances.length">
              <td colspan="6" class="empty-state">该样本还没有预警受理</td>
            </tr>
          </tbody>
        </table>

        <article v-if="processing" class="detail-card" data-testid="processing-result">
          <h4>上一轮受理 {{ processing.acceptance.acceptance_no }} 的原处理结果</h4>
          <p class="muted">审核状态：{{ processing.acceptance.status }}，已返回：{{ processing.acceptance.returned ? '是' : '否' }}</p>
          <dl class="detail-grid">
            <dt>浓度版本</dt><dd>{{ processing.acceptance.version_id }}</dd>
            <dt>采用浓度</dt><dd>{{ processing.acceptance.concentration }} {{ processing.acceptance.unit }}（归一 {{ processing.acceptance.normalized_mg_l }} mg/L）</dd>
            <dt>阈值判断</dt><dd>{{ processing.acceptance.threshold_judgement }}</dd>
            <dt>初筛结论</dt><dd>{{ processing.acceptance.decision }}</dd>
            <dt>处理时间</dt><dd>{{ (processing.processing_result as any)?.processed_at }}</dd>
          </dl>
        </article>

        <p v-if="confirmMessage" :class="confirmOk ? 'text-ok' : 'error-text'" data-testid="confirm-message">
          {{ confirmMessage }}
        </p>
      </template>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  confirmScreening,
  loadAcceptance,
  loadDutyDesk,
  reviewConcentrations,
  screenConcentrations,
} from '@/api/backend-service'
import type {
  Acceptance,
  DutyDesk,
  ReviewResult,
  ScreeningResult,
  VerificationReceipt,
} from '@/api/backend-service'

const ANALYTES = ['硝酸盐', '磷酸盐', '氨氮', '硅酸盐'] as const
type Analyte = (typeof ANALYTES)[number]

const form = reactive({
  station: '黄海站',
  sampleId: '',
  batchNo: '',
  readings: Object.fromEntries(
    ANALYTES.map((analyte) => [analyte, { concentration: '', unit: '' }]),
  ) as Record<Analyte, { concentration: string; unit: string }>,
})

const busy = ref(false)
const reviewError = ref('')
const lastBatchNo = ref('')
const receipt = ref<VerificationReceipt | null>(null)
const screening = ref<ScreeningResult | null>(null)
const deskSampleId = ref('')
const desk = ref<DutyDesk | null>(null)
const deskError = ref('')
const processing = ref<{ acceptance: Acceptance; processing_result: unknown } | null>(null)
const confirmMessage = ref('')
const confirmOk = ref(false)

const filledReadings = computed(() =>
  ANALYTES
    .map((analyte) => ({ analyte, ...form.readings[analyte] }))
    .filter((reading) => reading.concentration.trim() || reading.unit),
)

async function submitReview() {
  busy.value = true
  reviewError.value = ''
  screening.value = null
  try {
    const values: Record<string, string> = {}
    if (form.station) values['监测站点'] = form.station
    for (const reading of filledReadings.value) {
      values[`${reading.analyte}浓度`] = reading.concentration
      values[`${reading.analyte}浓度单位`] = reading.unit
    }
    const payload: Parameters<typeof reviewConcentrations>[0] = {
      values,
      batch_no: form.batchNo || undefined,
      readings: filledReadings.value,
    }
    if (form.sampleId.trim()) payload.sample_id = Number(form.sampleId)
    const result: ReviewResult = await reviewConcentrations(payload)
    lastBatchNo.value = result.batch_no
    form.batchNo = result.batch_no
    if (!result.ok) {
      reviewError.value = result.errors.join('；') || result.message
      receipt.value = null
      return
    }
    receipt.value = result.receipt
    deskSampleId.value = String(result.receipt?.sample_id ?? '')
    if (result.receipt) await loadDeskFor(result.receipt.sample_id)
  } catch (error) {
    reviewError.value = error instanceof Error ? error.message : '浓度核验失败'
  } finally {
    busy.value = false
  }
}

async function submitScreening() {
  if (!receipt.value) return
  busy.value = true
  reviewError.value = ''
  try {
    screening.value = await screenConcentrations({
      sample_id: receipt.value.sample_id,
      batch_no: receipt.value.batch_no,
    })
    if (screening.value.acceptance) {
      await loadDeskFor(receipt.value.sample_id)
    }
  } catch (error) {
    reviewError.value = error instanceof Error ? error.message : '赤潮初筛失败'
  } finally {
    busy.value = false
  }
}

async function loadDeskFor(sampleId?: number | string) {
  if (!sampleId) {
    deskError.value = '请先填写营养盐样本号'
    return
  }
  deskSampleId.value = String(sampleId)
  await loadDesk()
}

async function loadDesk() {
  deskError.value = ''
  processing.value = null
  confirmMessage.value = ''
  const sampleId = Number(deskSampleId.value)
  if (!Number.isInteger(sampleId) || sampleId <= 0) {
    deskError.value = '样本号必须是正整数'
    return
  }
  try {
    desk.value = await loadDutyDesk(sampleId)
  } catch (error) {
    desk.value = null
    deskError.value = error instanceof Error ? error.message : '值班台读取失败'
  }
}

async function viewProcessing(acceptanceNo: string) {
  try {
    const payload = await loadAcceptance(acceptanceNo)
    processing.value = payload
  } catch (error) {
    deskError.value = error instanceof Error ? error.message : '处理结果读取失败'
  }
}

async function confirm(acceptanceNo: string) {
  confirmMessage.value = ''
  try {
    const result = await confirmScreening(acceptanceNo)
    confirmOk.value = result.ok
    confirmMessage.value = result.ok
      ? `${result.message}，本次采用浓度 ${result.acceptance.concentration} ${result.acceptance.unit}`
      : result.message
    if (desk.value) desk.value = await loadDutyDesk(desk.value.sample_id)
  } catch (error) {
    confirmOk.value = false
    confirmMessage.value = error instanceof Error ? error.message : '值班确认失败'
  }
}

onMounted(() => {
  if (deskSampleId.value) void loadDesk()
})
</script>

<style scoped>
.panel { background: #fff; border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px; margin-bottom: 16px; }
.panel h3 { margin: 0 0 12px; font-size: 15px; }
.panel h4 { margin: 16px 0 8px; font-size: 13px; color: var(--muted); }
.review-form { display: flex; flex-wrap: wrap; gap: 12px; align-items: flex-end; }
.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.field input, .reading-row input, .reading-row select { padding: 6px 8px; border: 1px solid var(--border); border-radius: 6px; font-size: 13px; }
.reading-grid { flex-basis: 100%; display: flex; flex-wrap: wrap; gap: 10px; }
.reading-row { display: flex; align-items: center; gap: 6px; margin: 0; }
.reading-label { font-size: 12px; color: var(--muted); min-width: 48px; }
.reading-row input { width: 100px; }
.receipt { margin-top: 14px; border: 1px solid #b8d4ff; background: #f5f9ff; border-radius: 8px; padding: 12px; }
.receipt header, .acceptance-head { display: flex; flex-wrap: wrap; gap: 10px; align-items: baseline; }
.muted { color: var(--muted); font-size: 12px; }
.acceptance { margin-top: 12px; border: 1px solid var(--border); border-radius: 8px; padding: 12px; }
.detail-grid { display: grid; grid-template-columns: 160px 1fr; gap: 6px 12px; font-size: 13px; margin: 10px 0 0; }
.detail-grid dt { color: var(--muted); font-size: 12px; }
.detail-grid dd { margin: 0; }
.badge { font-size: 12px; padding: 1px 8px; border-radius: 10px; }
.badge-danger { background: #fde8e8; color: #c0392b; }
.badge-ok { background: #e8f5e9; color: #2e7d32; }
.detail-card { margin-top: 14px; border: 1px dashed var(--border); border-radius: 8px; padding: 12px; }
.text-danger { color: #c0392b; }
.text-ok { color: #2e7d32; }
</style>
