import { type CSSProperties, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowDown,
  Check,
  Copy,
  Maximize2,
  Minimize2,
  Terminal as TerminalIcon,
  Trash2,
} from 'lucide-react'
import type { TunnelStatus } from '../types'
import { backend } from '../wailsBridge'

type LogLevel = 'err' | 'warn' | 'ok' | 'info' | 'debug' | 'raw'

interface LogField {
  key: string
  value: string
}

interface ParsedTunnelLog {
  index: number
  raw: string
  timeLabel: string
  rawTime: string
  level: LogLevel
  levelText: string
  message: string
  errorDetail: string
  fields: LogField[]
  urls: string[]
}

const ANSI_ESCAPE_RE = /\x1b\[[0-9;]*[a-zA-Z]/g
const CLOUDFLARED_RE =
  /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+(INF|WRN|ERR|FTL|DBG|INFO|WARN|WARNING|ERROR|FATAL|DEBUG)\s+(.*)$/i
const FRPC_RE =
  /^(\d{4}[-/]\d{2}[-/]\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+\[([IWEFD])\]\s+(.*)$/
const URL_RE = /https?:\/\/[^\s|"'<>]+/g

function formatLocalHMS(isoOrTime: string): string {
  const trimmed = isoOrTime.trim()
  if (!trimmed) return ''
  // ISO timestamp (e.g. 2026-12-14T06:37:41Z) -> convert to local HH:MM:SS
  if (trimmed.includes('T')) {
    const dt = new Date(trimmed)
    if (!Number.isNaN(dt.getTime())) {
      return dt.toLocaleTimeString('zh-CN', {
        hour12: false,
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      })
    }
  }
  const hms = /(\d{2}:\d{2}:\d{2})/.exec(trimmed)
  return hms ? hms[1] : trimmed.slice(0, 8)
}

function normalizeLevel(token: string): { level: LogLevel; text: string } {
  const up = token.toUpperCase()
  if (up === 'ERR' || up === 'ERROR' || up === 'E' || up === 'FTL' || up === 'FATAL' || up === 'F') {
    return { level: 'err', text: up === 'FTL' || up === 'FATAL' || up === 'F' ? 'FTL' : 'ERR' }
  }
  if (up === 'WRN' || up === 'WARN' || up === 'WARNING' || up === 'W') {
    return { level: 'warn', text: 'WRN' }
  }
  if (up === 'DBG' || up === 'DEBUG' || up === 'D') {
    return { level: 'debug', text: 'DBG' }
  }
  if (up === 'INF' || up === 'INFO' || up === 'I') {
    return { level: 'info', text: 'INF' }
  }
  return { level: 'raw', text: 'LOG' }
}

function extractStructuredParts(body: string): {
  message: string
  errorDetail: string
  fields: LogField[]
} {
  let working = body.trim()
  let errorDetail = ''

  // Extract quoted error="..." (typical cloudflared error payload)
  const quotedErrRe = /\berror="([^"]*)"/
  const qm = quotedErrRe.exec(working)
  if (qm) {
    errorDetail = qm[1].trim()
    working = (working.slice(0, qm.index) + ' ' + working.slice(qm.index + qm[0].length))
      .replace(/\s{2,}/g, ' ')
      .trim()
  }

  // Peel trailing key=value tokens (e.g. connIndex=0 event=0 ip=198.18.0.175 location=nrt04)
  const trailingFields: LogField[] = []
  const trailingKvRe = /\s+([a-zA-Z][a-zA-Z0-9_.-]{0,24})=((?:"[^"]*")|(?:[^\s]+))$/
  while (true) {
    const m = trailingKvRe.exec(working)
    if (!m) break
    const key = m[1]
    const val = m[2].replace(/^"|"$/g, '')
    // Avoid peeling URL query strings or standalone assignment-like prose
    if (val.includes('://')) break
    trailingFields.unshift({ key, value: val })
    working = working.slice(0, m.index).trimEnd()
  }

  return {
    message: working,
    errorDetail,
    fields: trailingFields,
  }
}

function isSuccessMessage(text: string): boolean {
  const low = text.toLowerCase()
  return (
    low.includes('registered tunnel connection') ||
    low.includes('login to server success') ||
    low.includes('start proxy success') ||
    low.includes('trycloudflare.com')
  )
}

function parseTunnelLogLine(rawLine: string, index: number): ParsedTunnelLog {
  const cleaned = rawLine.replace(ANSI_ESCAPE_RE, '').trimEnd()
  const urls = Array.from(cleaned.matchAll(URL_RE), (m) => m[0])

  const cf = CLOUDFLARED_RE.exec(cleaned)
  if (cf) {
    const rawTime = cf[1]
    const norm = normalizeLevel(cf[2])
    const { message, errorDetail, fields } = extractStructuredParts(cf[3])
    const isOk = norm.level === 'info' && isSuccessMessage(message)
    return {
      index,
      raw: cleaned,
      timeLabel: formatLocalHMS(rawTime),
      rawTime,
      level: isOk ? 'ok' : norm.level,
      levelText: isOk ? 'OK' : norm.text,
      message: message || cleaned,
      errorDetail,
      fields,
      urls,
    }
  }

  const frp = FRPC_RE.exec(cleaned)
  if (frp) {
    const rawTime = frp[1]
    const norm = normalizeLevel(frp[2])
    const body = frp[3].trim()
    const isOk = norm.level === 'info' && isSuccessMessage(body)
    return {
      index,
      raw: cleaned,
      timeLabel: formatLocalHMS(rawTime),
      rawTime,
      level: isOk ? 'ok' : norm.level,
      levelText: isOk ? 'OK' : norm.text,
      message: body,
      errorDetail: '',
      fields: [],
      urls,
    }
  }

  // Fallback classification for plain lines
  const upper = cleaned.toUpperCase()
  let level: LogLevel = 'raw'
  let levelText = 'LOG'
  if (/\b(ERR|ERROR|FATAL|FAILED)\b/.test(upper)) {
    level = 'err'
    levelText = 'ERR'
  } else if (/\b(WRN|WARN|WARNING)\b/.test(upper)) {
    level = 'warn'
    levelText = 'WRN'
  } else if (isSuccessMessage(cleaned)) {
    level = 'ok'
    levelText = 'OK'
  } else if (/\b(INF|INFO)\b/.test(upper)) {
    level = 'info'
    levelText = 'INF'
  }

  return {
    index,
    raw: cleaned,
    timeLabel: '',
    rawTime: '',
    level,
    levelText,
    message: cleaned,
    errorDetail: '',
    fields: [],
    urls,
  }
}

function levelBadgeStyle(level: LogLevel): { bg: string; color: string; border: string } {
  switch (level) {
    case 'err':
      return {
        bg: 'var(--bad-soft)',
        color: 'var(--bad)',
        border: '1px solid rgba(220, 53, 69, 0.28)',
      }
    case 'warn':
      return {
        bg: 'var(--warn-soft)',
        color: 'var(--warn)',
        border: '1px solid rgba(217, 119, 6, 0.3)',
      }
    case 'ok':
      return {
        bg: 'var(--good-soft)',
        color: 'var(--good)',
        border: '1px solid rgba(14, 165, 122, 0.28)',
      }
    case 'info':
      return {
        bg: 'var(--accent-soft)',
        color: 'var(--accent)',
        border: '1px solid var(--line)',
      }
    default:
      return {
        bg: 'var(--surface-soft)',
        color: 'var(--muted)',
        border: '1px solid var(--line)',
      }
  }
}

function rowStyle(level: LogLevel): CSSProperties {
  if (level === 'err') {
    return {
      background: 'var(--bad-soft)',
    }
  }
  if (level === 'warn') {
    return {
      background: 'var(--warn-soft)',
    }
  }
  if (level === 'ok') {
    return {
      background: 'var(--good-soft)',
    }
  }
  return {}
}

interface Props {
  tunnelStatus: TunnelStatus
  onNotify: (type: 'ok' | 'err', text: string) => void
}

export default function TunnelLogPanel({ tunnelStatus, onNotify }: Props) {
  const [levelFilter, setLevelFilter] = useState<'all' | 'issues'>('all')
  const [expanded, setExpanded] = useState(false)
  const [autoScroll, setAutoScroll] = useState(true)
  const [atBottom, setAtBottom] = useState(true)
  const [copiedAll, setCopiedAll] = useState(false)
  const [copiedRowIdx, setCopiedRowIdx] = useState<number | null>(null)
  const [clearing, setClearing] = useState(false)
  const scrollRef = useRef<HTMLDivElement | null>(null)

  const parsedLogs = useMemo(
    () => tunnelStatus.logs.map((line, idx) => parseTunnelLogLine(line, idx)),
    [tunnelStatus.logs],
  )

  const { errCount, warnCount, hasQuicTunHint } = useMemo(() => {
    let errs = 0
    let warns = 0
    let quicTimeout = false
    let tunIp = false
    for (const item of parsedLogs) {
      if (item.level === 'err') errs++
      if (item.level === 'warn') warns++
      const low = item.raw.toLowerCase()
      if (low.includes('quic') && (low.includes('timeout') || low.includes('failed to dial'))) {
        quicTimeout = true
      }
      if (low.includes('ip=198.18.') || low.includes('198.18.0.')) {
        tunIp = true
      }
    }
    return {
      errCount: errs,
      warnCount: warns,
      hasQuicTunHint: quicTimeout && tunIp && !tunnelStatus.public_url,
    }
  }, [parsedLogs, tunnelStatus.public_url])

  const filteredLogs = useMemo(() => {
    if (levelFilter === 'issues') {
      return parsedLogs.filter((item) => item.level === 'err' || item.level === 'warn')
    }
    return parsedLogs
  }, [parsedLogs, levelFilter])

  useEffect(() => {
    const el = scrollRef.current
    if (!el || !autoScroll) return
    el.scrollTop = el.scrollHeight
    setAtBottom(true)
  }, [filteredLogs.length, expanded, autoScroll])

  const handleScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 28
    setAtBottom(nearBottom)
    if (!nearBottom && autoScroll) {
      setAutoScroll(false)
    } else if (nearBottom && !autoScroll) {
      setAutoScroll(true)
    }
  }

  const scrollToBottom = () => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    setAutoScroll(true)
    setAtBottom(true)
  }

  const copyAllLogs = async () => {
    if (filteredLogs.length === 0) return
    await navigator.clipboard.writeText(filteredLogs.map((l) => l.raw).join('\n'))
    setCopiedAll(true)
    onNotify('ok', `已复制 ${filteredLogs.length} 条隧道日志`)
    window.setTimeout(() => setCopiedAll(false), 1600)
  }

  const copySingleLine = async (item: ParsedTunnelLog) => {
    await navigator.clipboard.writeText(item.raw)
    setCopiedRowIdx(item.index)
    onNotify('ok', '已复制该行日志')
    window.setTimeout(() => {
      setCopiedRowIdx((cur) => (cur === item.index ? null : cur))
    }, 1400)
  }

  const handleClear = async () => {
    setClearing(true)
    try {
      await backend.clearTunnelLogs()
      onNotify('ok', '已清空隧道进程日志')
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setClearing(false)
    }
  }

  const issueCount = errCount + warnCount

  return (
    <div className="neko-card space-y-2.5">
      {/* Header Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <div
            className="flex h-6 w-6 items-center justify-center rounded-lg shrink-0"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            <TerminalIcon className="h-3.5 w-3.5" />
          </div>
          <span className="text-[13px] font-bold">隧道进程日志</span>

          <span
            className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold"
            style={{
              background: tunnelStatus.running ? 'var(--good-soft)' : 'var(--surface-soft)',
              color: tunnelStatus.running ? 'var(--good)' : 'var(--muted)',
            }}
          >
            <span
              className="h-1.5 w-1.5 rounded-full"
              style={{
                background: tunnelStatus.running ? 'var(--good)' : 'var(--muted)',
              }}
            />
            {tunnelStatus.running ? '运行中' : '未运行'}
          </span>

          {parsedLogs.length > 0 && (
            <span className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
              {parsedLogs.length} 条
            </span>
          )}

          {errCount > 0 && (
            <button
              type="button"
              onClick={() => setLevelFilter((cur) => (cur === 'issues' ? 'all' : 'issues'))}
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold transition hover:opacity-90"
              style={{
                background: 'var(--bad-soft)',
                color: 'var(--bad)',
                border: '1px solid rgba(220, 53, 69, 0.25)',
              }}
              data-tooltip="点击切换仅查看异常日志"
            >
              {errCount} 错误
            </button>
          )}

          {warnCount > 0 && (
            <button
              type="button"
              onClick={() => setLevelFilter((cur) => (cur === 'issues' ? 'all' : 'issues'))}
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold transition hover:opacity-90"
              style={{
                background: 'var(--warn-soft)',
                color: 'var(--warn)',
                border: '1px solid rgba(217, 119, 6, 0.25)',
              }}
              data-tooltip="点击切换仅查看异常日志"
            >
              {warnCount} 警告
            </button>
          )}
        </div>

        {/* Right Controls */}
        <div className="flex flex-wrap items-center gap-1.5">
          {parsedLogs.length > 0 && (
            <div className="neko-modes">
              <button
                type="button"
                aria-pressed={levelFilter === 'all'}
                onClick={() => setLevelFilter('all')}
              >
                全部
              </button>
              <button
                type="button"
                aria-pressed={levelFilter === 'issues'}
                onClick={() => setLevelFilter('issues')}
              >
                异常{issueCount > 0 ? ` (${issueCount})` : ''}
              </button>
            </div>
          )}

          <button
            type="button"
            onClick={copyAllLogs}
            disabled={filteredLogs.length === 0}
            className="neko-btn neko-btn-soft py-1 px-2 text-[11px]"
            data-tooltip="复制当前显示的日志"
          >
            {copiedAll ? (
              <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
            ) : (
              <Copy className="h-3 w-3" />
            )}
            复制
          </button>

          <button
            type="button"
            onClick={handleClear}
            disabled={parsedLogs.length === 0 || clearing}
            className="neko-btn neko-btn-soft py-1 px-2 text-[11px]"
            style={{ color: parsedLogs.length > 0 ? 'var(--bad)' : undefined }}
            data-tooltip="清空当前隧道日志缓存"
          >
            <Trash2 className="h-3 w-3" /> 清空
          </button>

          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="neko-btn neko-btn-soft py-1 px-2 text-[11px]"
            data-tooltip={expanded ? '收起日志高度' : '展开更大视野'}
          >
            {expanded ? (
              <Minimize2 className="h-3 w-3" />
            ) : (
              <Maximize2 className="h-3 w-3" />
            )}
          </button>
        </div>
      </div>

      {/* Process Last Error Banner */}
      {tunnelStatus.last_error && (
        <div
          className="flex items-start gap-2 rounded-xl px-3 py-2 text-[11.5px] leading-snug"
          style={{
            background: 'var(--bad-soft)',
            color: 'var(--bad)',
            border: '1px solid rgba(220, 53, 69, 0.28)',
          }}
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
          <span className="break-words select-text">{tunnelStatus.last_error}</span>
        </div>
      )}

      {/* Helpful Diagnosis Hint for QUIC + Proxy TUN IP (198.18.x.x) */}
      {hasQuicTunHint && (
        <div
          className="flex items-start gap-2 rounded-xl px-3 py-2 text-[11px] leading-relaxed"
          style={{
            background: 'var(--warn-soft)',
            color: 'var(--warn)',
            border: '1px solid rgba(217, 119, 6, 0.25)',
          }}
        >
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
          <span>
            检测到 Cloudflare QUIC 连接超时且目标解析到了代理虚拟网卡 IP（
            <code className="mono font-semibold">198.18.x.x</code>
            ），常见于代理软件 TUN 模式未放行 UDP/QUIC；建议为{' '}
            <code className="mono font-semibold">cloudflared</code>{' '}
            放行直连，或使用上方外部隧道（如 cpolar / FRP）。
          </span>
        </div>
      )}

      {/* Structured Log Console */}
      <div className="relative">
        <div
          ref={scrollRef}
          onScroll={handleScroll}
          className={`neko-subbox overflow-y-auto px-2 py-2 transition-[height] duration-200 select-text ${
            expanded ? 'h-[400px]' : 'h-56'
          }`}
        >
          {parsedLogs.length === 0 ? (
            <div
              className="flex h-full flex-col items-center justify-center gap-1.5 text-center text-xs"
              style={{ color: 'var(--muted)' }}
            >
              <TerminalIcon className="h-5 w-5 opacity-45" />
              <div>
                {tunnelStatus.running
                  ? '隧道已启动，等待进程输出日志...'
                  : '隧道未启动，点击右上角「启动隧道」后将在此实时显示连接日志'}
              </div>
            </div>
          ) : filteredLogs.length === 0 ? (
            <div
              className="flex h-full flex-col items-center justify-center gap-2 text-xs"
              style={{ color: 'var(--muted)' }}
            >
              <span>当前筛选条件下暂无异常日志</span>
              <button
                type="button"
                onClick={() => setLevelFilter('all')}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
              >
                显示全部日志
              </button>
            </div>
          ) : (
            <div className="space-y-1">
              {filteredLogs.map((item) => {
                const badge = levelBadgeStyle(item.level)
                return (
                  <div
                    key={item.index}
                    className="group relative flex items-start gap-2 rounded-lg px-2.5 py-1.5 text-[11.5px] leading-[1.55] transition-colors hover:bg-[var(--surface-soft)]"
                    style={rowStyle(item.level)}
                  >
                    {/* Time column */}
                    {item.timeLabel && (
                      <span
                        className="mono shrink-0 pt-[1px] text-[10.5px] tabular-nums"
                        style={{ color: 'var(--muted)', minWidth: '54px' }}
                        data-tooltip={item.rawTime ? `原始时间戳: ${item.rawTime}` : undefined}
                      >
                        {item.timeLabel}
                      </span>
                    )}

                    {/* Level badge */}
                    <span
                      className="mono shrink-0 mt-[1px] inline-flex items-center justify-center rounded px-1.5 py-[1px] text-[9.5px] font-bold tracking-wider"
                      style={{
                        background: badge.bg,
                        color: badge.color,
                        border: badge.border,
                        minWidth: '34px',
                      }}
                    >
                      {item.levelText}
                    </span>

                    {/* Message + structured error + kv chips */}
                    <div className="min-w-0 flex-1 pr-6 space-y-1">
                      <div
                        className="mono break-words"
                        style={{
                          color:
                            item.level === 'err'
                              ? 'var(--bad)'
                              : item.level === 'warn'
                                ? 'var(--warn)'
                                : item.level === 'ok'
                                  ? 'var(--good)'
                                  : 'var(--ink)',
                          fontWeight: item.level === 'err' || item.level === 'ok' ? 600 : 400,
                        }}
                      >
                        {item.message}
                      </div>

                      {item.errorDetail && (
                        <div
                          className="mono rounded-md px-2 py-1 text-[11px] leading-snug break-words"
                          style={{
                            background: 'var(--surface-strong)',
                            color: 'var(--bad)',
                            border: '1px solid rgba(220, 53, 69, 0.22)',
                          }}
                        >
                          {item.errorDetail}
                        </div>
                      )}

                      {item.fields.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1 pt-0.5">
                          {item.fields.map((f, fIdx) => (
                            <span
                              key={`${f.key}-${fIdx}`}
                              className="mono inline-flex items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-[1px] text-[10px]"
                              style={{
                                background: 'var(--surface-strong)',
                                border: '1px solid var(--line)',
                                color: 'var(--ink)',
                              }}
                            >
                              <span style={{ color: 'var(--muted)' }}>{f.key}=</span>
                              <span className="font-semibold">{f.value}</span>
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* Hover single-line copy button */}
                    <button
                      type="button"
                      onClick={() => copySingleLine(item)}
                      className="absolute right-1.5 top-1.5 rounded-md p-1 opacity-0 transition group-hover:opacity-100 hover:bg-[var(--surface-strong)]"
                      style={{ color: copiedRowIdx === item.index ? 'var(--good)' : 'var(--muted)' }}
                      data-tooltip="复制此行原始日志"
                    >
                      {copiedRowIdx === item.index ? (
                        <Check className="h-3 w-3" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                    </button>
                  </div>
                )
              })}
            </div>
          )}
        </div>

        {/* Floating Jump-to-Bottom Pill when scrolled up */}
        {!atBottom && filteredLogs.length > 0 && (
          <button
            type="button"
            onClick={scrollToBottom}
            className="neko-btn neko-btn-primary absolute bottom-3 right-3 py-1 px-2.5 text-[11px] shadow-md"
          >
            <ArrowDown className="h-3 w-3" /> 最新日志
          </button>
        )}
      </div>
    </div>
  )
}
