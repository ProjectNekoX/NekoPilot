export type AlertSeverity = 'err' | 'warn'
export type EngineFallbackLevel = 'err' | 'warn' | 'info' | 'raw'

export interface LogAnomalyInfo {
  severity: AlertSeverity
  summary: string
  // Startup banner warnings (e.g. Turbo mode reminder) are still counted in logs,
  // but should not trigger pop-up alert toasts on every app boot.
  isStartupNotice?: boolean
}

export interface UnstructuredEngineLogClassification {
  level: EngineFallbackLevel
  levelText: string
  isStartupNotice?: boolean
}

const ANSI_ESCAPE_RE = /\x1b\[[0-9;]*[a-zA-Z]/g
const STREAM_PREFIX_RE = /^\[(stdout|stderr|supervisor)\]\s?/i
const ENGINE_STD_RE =
  /^(\d{4}-\d{2}-\d{2}\s+(\d{2}:\d{2}:\d{2})(?:\.\d+)?)\s+\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\]\s+([^:\s]+):\s*(.*)$/i
const TOOL_MSG_RE = /^(ALLOW|DENY|ERROR)\s+([^\s(]+)(?:\s+\(([^)]+)\))?(.*)$/
const HTTP_MSG_RE = /^(GET|POST|PUT|DELETE|PATCH|OPTIONS|HEAD)\s+(\S+)\s*->\s*(\d{3})(?:\s+\(([^)]+)\))?(.*)$/

const CLOUDFLARED_RE =
  /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))\s+(INF|WRN|ERR|FTL|DBG|INFO|WARN|WARNING|ERROR|FATAL|DEBUG)\s+(.*)$/i
const FRPC_RE =
  /^(\d{4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+\[([IWEFD])\]\s+(.*)$/

// Unstructured Python / runtime error patterns (checked BEFORE warning patterns)
const UNSTRUCTURED_ERROR_COLON_RE = /\b(?:[A-Z_]*ERROR|[A-Z_]*EXCEPTION|CRITICAL|FATAL)\s*:/
const PYTHON_EXCEPTION_LINE_RE = /^(?:[a-z_][\w.]*\.)?[A-Z]\w*(?:Error|Exception)\b/

// Unstructured warning patterns (matches WARNING:, WARN:, UserWarning:, DeprecationWarning:, etc.)
const UNSTRUCTURED_WARNING_COLON_RE = /\b(?:[A-Z_]*WARNING|WARN)\s*:/

function shortenText(text: string, maxLen = 72): string {
  const cleaned = text.replace(/\s+/g, ' ').trim()
  if (cleaned.length <= maxLen) return cleaned
  return `${cleaned.slice(0, maxLen - 1)}…`
}

export function isEngineStartupNoticeMessage(msg: string): boolean {
  return msg.toUpperCase().includes('TURBO UNRESTRICTED MODE IS ENABLED')
}

/**
 * Shared fallback classifier for unstructured (non-timestamped) engine log lines.
 * Used by BOTH notification alerts (App.tsx) and the EngineLogs viewer (EngineLogs.tsx)
 * so anomaly counts and displayed log levels always remain strictly consistent.
 *
 * Priority:
 *   1. ERROR / CRITICAL / FATAL / Traceback / Python Exception
 *   2. WARNING / WARN / Python Warning (e.g. UserWarning, DeprecationWarning)
 *   3. INFO
 *   4. Raw / plain output (stderr is NOT unconditionally escalated to error)
 */
export function classifyUnstructuredEngineLog(
  body: string,
  stream: string,
): UnstructuredEngineLogClassification {
  const trimmed = body.trim()
  const upper = body.toUpperCase()

  if (
    upper.includes('[ERROR]') ||
    upper.includes('[CRITICAL]') ||
    upper.includes('[FATAL]') ||
    upper.includes('TRACEBACK (MOST RECENT CALL LAST)') ||
    UNSTRUCTURED_ERROR_COLON_RE.test(upper) ||
    PYTHON_EXCEPTION_LINE_RE.test(trimmed)
  ) {
    return {
      level: 'err',
      levelText: upper.includes('[CRITICAL]') ? 'CRT' : 'ERR',
    }
  }

  if (
    upper.includes('[WARNING]') ||
    upper.includes('[WARN]') ||
    UNSTRUCTURED_WARNING_COLON_RE.test(upper)
  ) {
    return {
      level: 'warn',
      levelText: 'WRN',
      isStartupNotice: isEngineStartupNoticeMessage(body),
    }
  }

  if (upper.includes('[INFO]')) {
    return { level: 'info', levelText: 'INF' }
  }

  return {
    level: 'raw',
    levelText: stream === 'stderr' ? 'STD' : 'LOG',
  }
}

export function classifyEngineLogAnomaly(rawLine: string): LogAnomalyInfo | null {
  const cleaned = rawLine.replace(ANSI_ESCAPE_RE, '').trimEnd()
  const prefixMatch = STREAM_PREFIX_RE.exec(cleaned)
  const stream = prefixMatch ? prefixMatch[1].toLowerCase() : ''
  const body = prefixMatch ? cleaned.slice(prefixMatch[0].length) : cleaned

  if (!body.trim() || /^[╭├╰│]/.test(body)) {
    return null
  }

  const m = ENGINE_STD_RE.exec(body)
  if (m) {
    const rawLevel = m[3].toUpperCase()
    const loggerFull = m[4].trim().toLowerCase()
    const msg = m[5].trim()

    if (loggerFull === 'nekopilot.tool') {
      const tm = TOOL_MSG_RE.exec(msg)
      if (tm) {
        const decision = tm[1]
        const toolName = tm[2]
        if (decision === 'ERROR' || rawLevel === 'ERROR' || rawLevel === 'CRITICAL') {
          return { severity: 'err', summary: `工具执行失败：${toolName}` }
        }
        if (decision === 'DENY' || rawLevel === 'WARNING' || rawLevel === 'WARN') {
          return { severity: 'warn', summary: `工具调用被拦截：${toolName}` }
        }
      }
    }

    if (loggerFull === 'nekopilot.http') {
      const hm = HTTP_MSG_RE.exec(msg)
      if (hm) {
        const method = hm[1]
        const path = hm[2]
        const status = Number(hm[3])
        if (status >= 500 || rawLevel === 'ERROR' || rawLevel === 'CRITICAL') {
          return { severity: 'err', summary: `HTTP ${status} 服务端异常：${method} ${path}` }
        }
        if (status >= 400 || rawLevel === 'WARNING' || rawLevel === 'WARN') {
          if (status === 429) {
            return { severity: 'warn', summary: `请求触发频率限制 (429)：${path}` }
          }
          if (status === 401 || status === 403) {
            return { severity: 'warn', summary: `鉴权/访问被拒绝 (${status})：${path}` }
          }
          return { severity: 'warn', summary: `HTTP ${status} 异常：${method} ${path}` }
        }
      }
    }

    if (rawLevel === 'ERROR' || rawLevel === 'CRITICAL') {
      return { severity: 'err', summary: `引擎错误：${shortenText(msg)}` }
    }
    if (rawLevel === 'WARNING' || rawLevel === 'WARN') {
      return {
        severity: 'warn',
        summary: `引擎警告：${shortenText(msg)}`,
        isStartupNotice: isEngineStartupNoticeMessage(msg),
      }
    }
    return null
  }

  const fallback = classifyUnstructuredEngineLog(body, stream)
  if (fallback.level === 'err') {
    return { severity: 'err', summary: `引擎异常：${shortenText(body)}` }
  }
  if (fallback.level === 'warn') {
    return {
      severity: 'warn',
      summary: `引擎警告：${shortenText(body)}`,
      isStartupNotice: fallback.isStartupNotice,
    }
  }
  return null
}

export function classifyTunnelLogAnomaly(rawLine: string): LogAnomalyInfo | null {
  const cleaned = rawLine.replace(ANSI_ESCAPE_RE, '').trimEnd()
  if (!cleaned) return null

  const cf = CLOUDFLARED_RE.exec(cleaned)
  if (cf) {
    const lvl = cf[2].toUpperCase()
    const body = cf[3].trim()
    if (lvl === 'ERR' || lvl === 'ERROR' || lvl === 'FTL' || lvl === 'FATAL') {
      const qm = /\berror="([^"]*)"/.exec(body)
      const detail = qm ? qm[1] : body
      return { severity: 'err', summary: `隧道连接错误：${shortenText(detail)}` }
    }
    if (lvl === 'WRN' || lvl === 'WARN' || lvl === 'WARNING') {
      return { severity: 'warn', summary: `隧道警告：${shortenText(body)}` }
    }
    return null
  }

  const frp = FRPC_RE.exec(cleaned)
  if (frp) {
    const lvl = frp[2].toUpperCase()
    const body = frp[3].trim()
    if (lvl === 'E' || lvl === 'F') {
      return { severity: 'err', summary: `FRP 隧道错误：${shortenText(body)}` }
    }
    if (lvl === 'W') {
      return { severity: 'warn', summary: `FRP 隧道警告：${shortenText(body)}` }
    }
    return null
  }

  const upper = cleaned.toUpperCase()
  if (/\b(ERR|ERROR|FATAL|FAILED)\b/.test(upper)) {
    return { severity: 'err', summary: `隧道异常：${shortenText(cleaned)}` }
  }
  if (/\b(WRN|WARN|WARNING)\b/.test(upper)) {
    return { severity: 'warn', summary: `隧道警告：${shortenText(cleaned)}` }
  }
  return null
}
