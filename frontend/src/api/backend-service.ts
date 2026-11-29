import { fetchJson, request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---------------------------------------------------------------------------
// 营养盐浓度核验 → 赤潮预警初筛
// ---------------------------------------------------------------------------

export type ConcentrationReading = {
  analyte: string
  concentration: string
  unit: string
}

export type ConcentrationVersion = {
  version_id: string
  sample_id: number
  station: string
  analyte: string
  concentration: string
  unit: string
  normalized_mg_l: string
  normalized_unit: string
  threshold_mg_l: string
  exceeds_threshold: boolean
  threshold_judgement: string
  valid: boolean
  state: string
  source: string
  supersedes: string | null
  screening_acceptance_no: string | null
}

export type VerificationReceipt = {
  receipt_no: string
  batch_no: string
  sample_id: number
  station: string
  verified_at: string
  summary: string
  versions: ConcentrationVersion[]
  primary_version_id: string
  threshold_determination: {
    analyte: string
    version_id: string
    concentration: string
    unit: string
    normalized_mg_l: string
    threshold_mg_l: string
    exceeds_threshold: boolean
    threshold_judgement: string
  }
}

export type ReviewResult = {
  ok: boolean
  message: string
  batch_no: string
  batch_status: string
  errors: string[]
  receipt: VerificationReceipt | null
  versions: ConcentrationVersion[]
  reused_versions?: ConcentrationVersion[]
}

export type Acceptance = {
  acceptance_no: string
  sample_id: number
  analyte: string
  version_id: string
  concentration: string
  unit: string
  normalized_mg_l: string
  threshold_mg_l: string
  exceeds_threshold: boolean
  threshold_judgement: string
  decision: string
  alert_required: boolean
  status: string
  returned: boolean
  release_guidance: string
  can_continue: boolean
  requires_review: boolean
  previous_acceptance_no: string | null
  processing_result: Record<string, unknown> | null
}

export type ScreeningResult = {
  ok: boolean
  message: string
  batch_no: string
  batch_status: string
  errors: string[]
  duplicate: boolean
  acceptance: Acceptance | null
  version: ConcentrationVersion | null
  release_guidance: string
  can_continue: boolean
  requires_review: boolean
}

export type DutyDesk = {
  sample_id: number
  found: boolean
  station: string
  versions: ConcentrationVersion[]
  valid_pending_versions: ConcentrationVersion[]
  valid_pending_version_count: number
  acceptances: Acceptance[]
  latest_acceptance: Acceptance | null
  previous_unreturned_acceptance: Acceptance | null
  review_required: boolean
  review_reason: string
  can_continue_confirm: boolean
  next_action: string
  adopted_concentration: (ConcentrationVersion & Record<string, unknown>) | null
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) {
    const detail = await response.text()
    throw new Error(`接口返回 ${response.status}：${detail || '数据未更新'}`)
  }
  return (await response.json()) as T
}

export function reviewConcentrations(
  payload: {
    sample_id?: number
    station?: string
    values?: Record<string, string>
    readings?: ConcentrationReading[]
    batch_no?: string
    operator?: string
  },
): Promise<ReviewResult> {
  return postJson<ReviewResult>('/api/nutrient_monitor/review', payload)
}

export function screenConcentrations(
  payload: {
    sample_id?: number
    version_id?: string
    analyte?: string
    unit?: string
    batch_no?: string
    operator?: string
  },
): Promise<ScreeningResult> {
  return postJson<ScreeningResult>('/api/red_tide_alert/screenings', payload)
}

export function confirmScreening(
  acceptanceNo: string,
  batchNo?: string,
): Promise<{ ok: boolean; message: string; acceptance: Acceptance; duty_desk: DutyDesk }> {
  return postJson(`/api/red_tide_alert/screenings/${acceptanceNo}/confirm`, {
    batch_no: batchNo,
  })
}

export function loadDutyDesk(sampleId: number): Promise<DutyDesk> {
  return fetchJson<DutyDesk>(`/api/red_tide_alert/duty-desk/${sampleId}`)
}

export function loadAcceptance(
  acceptanceNo: string,
): Promise<{ acceptance: Acceptance; processing_result: unknown; duty_desk: DutyDesk }> {
  return fetchJson(`/api/red_tide_alert/screenings/${acceptanceNo}`)
}

export function loadSampleHistory(sampleId: number): Promise<Record<string, unknown>> {
  return fetchJson(`/api/nutrient_monitor/history/${sampleId}`)
}
