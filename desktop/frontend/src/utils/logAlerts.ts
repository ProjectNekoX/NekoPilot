export type AlertSeverity = 'err' | 'warn'

export interface LogAnomalyInfo {
  severity: AlertSeverity
  summary: string
  // Startup banner warnings (e.g. Turbo mode reminder) are still counted in logs,
  // but should not trigger pop-up alert toasts on every app boot.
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

function shortenText(text: string, maxLen = 72): string {
  const cleaned = text.replace(/\s+/g, ' ').trim()
  if (cleaned.length <= maxLen) return cleaned
  return `${cleaned.slice(0, maxLen - 1)}…`
}

export function classifyEngineLogAnomaly(rawLine: string): LogAnomalyInfo | null {
  const cleaned = rawLine.replace(ANSI_ESCAPE_RE, '').trimEnd()
  const prefixMatch = STREAM_PREFIX_RE.exec(cleaned)
  const stream = prefixMatch ? prefixMatch[1].toLowerCase() : ''
  const body = prefixMatch ? cleaned.slice(prefixMatch[0].length) : cleaned

  if (/^[╭├╰│]/.test(body)) {
    return null
  }

  const m = ENGINE_STD_RE.exec(body)
  if (m) {
    const rawLevel = m[3].toUpperCase()
    const loggerFull = m[4].trim().toLowerCase()
    const msg = m[5].trim()

    if (loggerFull === 'local_pc_mcp.tool') {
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

    if (loggerFull === 'local_pc_mcp.http') {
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
      const isTurboStartup = msg.includes('TURBO UNRESTRICTED MODE IS ENABLED')
      return {
        severity: 'warn',
        summary: `引擎警告：${shortenText(msg)}`,
        isStartupNotice: isTurboStartup,
      }
    }
    return null
  }

  const upper = body.toUpperCase()
  if (
    upper.includes('[ERROR]') ||
    upper.includes('[CRITICAL]') ||
    upper.includes('TRACEBACK (MOST RECENT CALL LAST)') ||
    /\b(ERROR|CRITICAL|EXCEPTION):/.test(upper) ||
    stream === 'stderr'
  ) {
    return { severity: 'err', summary: `引擎异常：${shortenText(body)}` }
  }
  if (upper.includes('[WARNING]') || upper.includes('[WARN]') || /\bWARNING:/.test(upper)) {
    const isTurboStartup = upper.includes('TURBO UNRESTRICTED MODE IS ENABLED')
    return {
      severity: 'warn',
      summary: `引擎警告：${shortenText(body)}`,
      isStartupNotice: isTurboStartup,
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
