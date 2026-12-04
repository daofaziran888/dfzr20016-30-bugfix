/**
 * 阈值配置页的前端校验，与后端 ThresholdService 的写入口径保持一致：
 * min_confidence / confidence_margin 只接受 0~1 的有限数字，
 * nan、inf、-Infinity 以及越界值在提交前就被拦下，避免页面配置与实际判停对不上。
 */
const PROBABILITY_PARAMS = new Set(['min_confidence', 'confidence_margin'])

export function validateThresholdCreate(
  moduleKey: string,
  values: Record<string, string>,
): string | null {
  if (moduleKey !== 'threshold') return null
  const param = values['参数名称']?.trim() ?? ''
  const raw = values['当前阈值']?.trim() ?? ''
  if (!param || !PROBABILITY_PARAMS.has(param)) return null

  // Number(undefined/'') 为 NaN 会被 isFinite 拦截；显式覆盖 NaN/Infinity 字符串。
  const normalized = raw.toLowerCase()
  if (['nan', 'inf', '-inf', 'infinity', '-infinity', '+infinity'].includes(normalized)) {
    return '当前阈值需为有限数字，不接受 nan、inf 等异常值'
  }
  const num = Number(raw)
  if (!Number.isFinite(num)) {
    return '当前阈值需为有限数字，不接受 nan、inf 等异常值'
  }
  if (num < 0 || num > 1) {
    return `${param} 只接受 0 到 1 之间的数字`
  }
  return null
}
