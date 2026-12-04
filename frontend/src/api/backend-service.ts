import { fetchJson, request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult, ThresholdDiagnostics } from '@/data/types'

export { moduleMeta }
export type { ThresholdDiagnostics }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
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

export type ThresholdDiagnosticsPayload = ThresholdDiagnostics

export async function fetchThresholdDiagnostics(): Promise<ThresholdDiagnostics> {
  return fetchJson<ThresholdDiagnostics>('/api/threshold/diagnostics')
}

export type RecoveryReviewItem = {
  review_id: number
  登记编号: string
  关联咨询编号: string
  来源: string
  原判停可核实: boolean
  当前状态: string
  接手状态: string
  误转纠正状态: string
  处置建议: string
}

export async function fetchRecoveryReviews(): Promise<RecoveryReviewItem[]> {
  const payload = await fetchJson<{ items: RecoveryReviewItem[] }>('/api/recovery/reviews')
  return payload.items
}

export type RecoveryOrder = {
  id: number
  登记编号: string
  status: string
  items: Array<{ review_id: number; state: string; note: string }>
  execution_count: number
}

export async function openRecoveryOrder(reviewIds: number[], operator: string): Promise<RecoveryOrder> {
  const response = await request('/api/recovery/orders', {
    method: 'POST',
    body: JSON.stringify({ review_ids: reviewIds, operator }),
  })
  if (!response.ok) throw new Error('恢复单受理失败')
  return (await response.json()).order as RecoveryOrder
}

export async function executeRecoveryOrder(orderId: number): Promise<RecoveryOrder> {
  const response = await request(`/api/recovery/orders/${orderId}/execute`, { method: 'POST' })
  if (!response.ok) throw new Error('恢复单执行失败')
  return (await response.json()).order as RecoveryOrder
}

export async function requestReviewClaim(reviewId: number, agent: string) {
  const response = await request(`/api/recovery/reviews/${reviewId}/claims`, {
    method: 'POST',
    body: JSON.stringify({ agent }),
  })
  if (!response.ok) throw new Error('接手申请提交失败')
  return (await response.json()).claim as { id: number; 申请编号: string; state: string }
}
