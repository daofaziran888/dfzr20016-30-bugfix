/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}

export type ThresholdDiagnostics = {
  thresholds: Array<{
    param: string
    effective_value: number | null
    source: string
    fell_back_to_default: boolean
    has_abnormal_residue: boolean
    note?: string
  }>
  defaults: Record<string, number>
  abnormal_count: number
  abnormal_records: Array<{
    id: number
    登记编号: string
    参数名称: string
    异常阈值: string
    负责人: string
    生效时间: string
    status: string
  }>
  full_score_explanation: string
}
