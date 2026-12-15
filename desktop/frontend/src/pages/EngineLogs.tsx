import { type CSSProperties, useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDown,
  Check,
  Copy,
  RefreshCw,
  Search,
  Terminal as TerminalIcon,
  Trash2,
} from 'lucide-react'
import type { EngineState } from '../types'
import ConfirmModal, { type ConfirmModalState } from '../components/ConfirmModal'
import {
  classifyUnstructuredEngineLog,
  isEngineStartupNoticeMessage,
} from '../utils/logAlerts'

interface Props {
  engineState: EngineState
  engineLogs: string[]
  onRefresh: () => void
  onClearLogs: () => void
  onNotify: (type: 'ok' | 'err', text: string) => void
}

type LogLevel = 'err' | 'warn' | 'ok' | 'info' | 'debug' | 'raw'
type FilterMode = 'all' | 'tool' | 'info' | 'warn'

interface ParsedEngineLog {
  kind: 'entry'
  index: number
  raw: string
  stream: string
  timeLabel: string
  fullTime: string
  level: LogLevel
  levelText: string
  loggerFull: string
  loggerShort: string
  message: string
  // Structured fields for tool / HTTP entries
  toolDecision?: 'ALLOW' | 'DENY' | 'ERROR'
  toolName?: string
  httpMethod?: string
  httpPath?: string
  httpStatus?: number
  metaChips: string[]
  // Expected startup reminder (e.g. Turbo mode banner warning); kept visible in log stream
  // without inflating the anomaly counter or cluttering the "异常" filter tab.
  isStartupNotice?: boolean
}

interface ParsedBannerBlock {
  kind: 'banner'
  index: number
  rawLines: string[]
  lines: string[]
}

type RenderItem = ParsedEngineLog | ParsedBannerBlock

const AUTO_SCROLL_KEY = 'nekopilot_engine_logs_autoscroll'
const ANSI_ESCAPE_RE = /\x1b\[[0-9;]*[a-zA-Z]/g
const STREAM_PREFIX_RE = /^\[(stdout|stderr|supervisor)\]\s?/i
const ENGINE_STD_RE =
  /^(\d{4}-\d{2}-\d{2}\s+(\d{2}:\d{2}:\d{2})(?:\.\d+)?)\s+\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\]\s+([^:\s]+):\s*(.*)$/i
const TOOL_MSG_RE = /^(ALLOW|DENY|ERROR)\s+([^\s(]+)(?:\s+\(([^)]+)\))?(.*)$/
const HTTP_MSG_RE = /^(GET|POST|PUT|DELETE|PATCH|OPTIONS|HEAD)\s+(\S+)\s*->\s*(\d{3})(?:\s+\(([^)]+)\))?(.*)$/

function readPersistedAutoScroll(): boolean {
  try {
    const raw = window.localStorage.getItem(AUTO_SCROLL_KEY)
    if (raw === '0' || raw === 'false') return false
    if (raw === '1' || raw === 'true') return true
  } catch {
    // ignore storage errors
  }
  return true
}

function stripStreamPrefix(line: string): { stream: string; body: string } {
  const m = STREAM_PREFIX_RE.exec(line)
  if (!m) return { stream: '', body: line }
  return { stream: m[1].toLowerCase(), body: line.slice(m[0].length) }
}

function isBannerLine(line: string): boolean {
  const { body } = stripStreamPrefix(line)
  return /^[╭├╰│]/.test(body)
}

function shortenLogger(loggerName: string): string {
  const low = loggerName.toLowerCase()
  if (low === 'nekopilot.tool') return 'TOOL'
  if (low === 'nekopilot.http') return 'HTTP'
  if (low === 'nekopilot.server') return 'SERVER'
  if (low === 'nekopilot.oauth') return 'OAUTH'
  if (low === 'nekopilot.gui' || low === 'nekopilot.gui_indicator') return 'GUI'
  if (low === 'nekopilot.browser') return 'BROWSER'
  if (low === 'nekopilot.admin') return 'ADMIN'
  if (low.includes('streamable_http')) return 'MCP'
  if (low.startsWith('uvicorn')) return 'UVICORN'
  const parts = loggerName.split('.')
  const tail = parts[parts.length - 1] || loggerName
  return tail.length > 10 ? tail.slice(0, 10).toUpperCase() : tail.toUpperCase()
}

function normalizeLevel(rawLevel: string): { level: LogLevel; text: string } {
  const up = rawLevel.toUpperCase()
  if (up === 'ERROR' || up === 'CRITICAL') {
    return { level: 'err', text: up === 'CRITICAL' ? 'CRT' : 'ERR' }
  }
  if (up === 'WARNING' || up === 'WARN') {
    return { level: 'warn', text: 'WRN' }
  }
  if (up === 'DEBUG') {
    return { level: 'debug', text: 'DBG' }
  }
  if (up === 'INFO') {
    return { level: 'info', text: 'INF' }
  }
  return { level: 'raw', text: 'LOG' }
}

function splitMetaChips(rawMeta?: string): string[] {
  if (!rawMeta) return []
  return rawMeta
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => part.replace(/^client=/i, ''))
}

function parseEngineLogLine(rawLine: string, index: number): ParsedEngineLog {
  const cleaned = rawLine.replace(ANSI_ESCAPE_RE, '').trimEnd()
  const { stream, body } = stripStreamPrefix(cleaned)
  const m = ENGINE_STD_RE.exec(body)

  if (m) {
    const fullTime = m[1]
    const timeLabel = m[2]
    const norm = normalizeLevel(m[3])
    const loggerFull = m[4].trim()
    const loggerShort = shortenLogger(loggerFull)
    const msg = m[5].trim()

    let level = norm.level
    let levelText = norm.text
    let toolDecision: 'ALLOW' | 'DENY' | 'ERROR' | undefined
    let toolName: string | undefined
    let httpMethod: string | undefined
    let httpPath: string | undefined
    let httpStatus: number | undefined
    let metaChips: string[] = []
    let displayMessage = msg

    const tm = TOOL_MSG_RE.exec(msg)
    if (tm && loggerShort === 'TOOL') {
      toolDecision = tm[1] as 'ALLOW' | 'DENY' | 'ERROR'
      toolName = tm[2]
      metaChips = splitMetaChips(tm[3])
      displayMessage = (tm[4] || '').trim()
      if (toolDecision === 'DENY' && level === 'info') {
        level = 'warn'
        levelText = 'WRN'
      } else if (toolDecision === 'ERROR' && level === 'info') {
        level = 'err'
        levelText = 'ERR'
      }
    } else {
      const hm = HTTP_MSG_RE.exec(msg)
      if (hm && loggerShort === 'HTTP') {
        httpMethod = hm[1]
        httpPath = hm[2]
        httpStatus = Number(hm[3])
        metaChips = splitMetaChips(hm[4])
        displayMessage = (hm[5] || '').trim()
        if (httpStatus >= 500 && level === 'info') {
          level = 'err'
          levelText = 'ERR'
        } else if (httpStatus >= 400 && level === 'info') {
          level = 'warn'
          levelText = 'WRN'
        }
      } else if (
        level === 'info' &&
        (msg.toLowerCase().includes('session manager started') ||
          msg.toLowerCase().includes('starting nekopilot data plane'))
      ) {
        level = 'ok'
        levelText = 'OK'
      }
    }

    return {
      kind: 'entry',
      index,
      raw: cleaned,
      stream,
      timeLabel,
      fullTime,
      level,
      levelText,
      loggerFull,
      loggerShort,
      message: displayMessage,
      toolDecision,
      toolName,
      httpMethod,
      httpPath,
      httpStatus,
      metaChips,
      isStartupNotice: isEngineStartupNoticeMessage(msg),
    }
  }

  // Fallback for non-standard lines (tracebacks, Python warnings, supervisor notices, raw stderr)
  // Shares exact classification rules with logAlerts.ts so notification counts match log levels.
  const fallback = classifyUnstructuredEngineLog(body, stream)

  return {
    kind: 'entry',
    index,
    raw: cleaned,
    stream,
    timeLabel: '',
    fullTime: '',
    level: fallback.level,
    levelText: fallback.levelText,
    loggerFull: stream ? `[${stream}]` : '',
    loggerShort: stream === 'supervisor' ? 'SUPV' : '',
    message: body,
    metaChips: [],
    isStartupNotice: fallback.isStartupNotice,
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

function renderBannerInfoValue(keyName: string, rawValue: string) {
  const k = keyName.trim().toLowerCase()
  if (k === 'mode') {
    const isTurbo = rawValue.toUpperCase().includes('TURBO')
    return (
      <span className={isTurbo ? 'neko-banner-warn' : 'neko-banner-good'}>{rawValue}</span>
    )
  }
  if (k === 'auth' || k === 'sse') {
    return <span className="neko-banner-good">{rawValue}</span>
  }
  if (k === 'data' || k === 'admin' || k === 'public') {
    const urlMatch = /(https?:\/\/\S+)/.exec(rawValue)
    if (urlMatch) {
      const start = urlMatch.index
      const end = start + urlMatch[0].length
      return (
        <>
          <span>{rawValue.slice(0, start)}</span>
          <span className="neko-banner-url">{urlMatch[0]}</span>
          <span style={{ color: 'var(--muted)' }}>{rawValue.slice(end)}</span>
        </>
      )
    }
    return <span className="neko-banner-url">{rawValue}</span>
  }
  if (k === 'modules') {
    return <span className="neko-banner-mods">{rawValue}</span>
  }
  return <span>{rawValue}</span>
}

function renderBannerLine(body: string, keyIdx: number) {
  // Border lines: ╭──...──╮, ├──...──┤, ╰──...──╯
  if (/^[╭├╰]/.test(body)) {
    return (
      <div key={keyIdx} className="neko-banner-frame whitespace-pre leading-[1.22]">
        {body}
      </div>
    )
  }

  if (body.startsWith('│') && body.endsWith('│')) {
    const inner = body.slice(1, -1)

    // Structured info row: Mode / Data / Admin / Public / Modules (with optional right `| Auth : ...`)
    const infoMatch = /^(\s*)(Mode|Data|Admin|Public|Modules)(\s*:\s*)(.*)$/.exec(inner)
    if (infoMatch) {
      const [, leadSpace, keyName, colonPart, rest] = infoMatch
      const pipeMatch = /^(.*?)(\s*\|\s*)(Auth|SSE)(\s*:\s*)(.*)$/.exec(rest)
      return (
        <div key={keyIdx} className="whitespace-pre leading-[1.28]">
          <span className="neko-banner-frame">│</span>
          <span>{leadSpace}</span>
          <span className="neko-banner-key">{keyName}</span>
          <span className="neko-banner-sep">{colonPart}</span>
          {pipeMatch ? (
            <>
              {renderBannerInfoValue(keyName, pipeMatch[1])}
              <span className="neko-banner-sep">{pipeMatch[2]}</span>
              <span className="neko-banner-key">{pipeMatch[3]}</span>
              <span className="neko-banner-sep">{pipeMatch[4]}</span>
              {renderBannerInfoValue(pipeMatch[3], pipeMatch[5])}
            </>
          ) : (
            renderBannerInfoValue(keyName, rest)
          )}
          <span className="neko-banner-frame">│</span>
        </div>
      )
    }

    // ASCII logo + mascot / subtitle line: split left logo (first ~46 cols) and right mascot/subtitle
    const splitCol = Math.min(46, inner.length)
    const leftArt = inner.slice(0, splitCol)
    const rightPart = inner.slice(splitCol)

    const verMatch = /(v\d+\.\d+\.\d+)/.exec(rightPart)
    const isSubtitle =
      rightPart.includes('NekoPilot MCP Engine') || rightPart.includes('Sakura Control Core')

    return (
      <div key={keyIdx} className="whitespace-pre leading-[1.2]">
        <span className="neko-banner-frame">│</span>
        <span className="neko-banner-art-grad">{leftArt}</span>
        {verMatch ? (
          <>
            <span className="neko-banner-cat">{rightPart.slice(0, verMatch.index)}</span>
            <span className="neko-banner-ver">{verMatch[0]}</span>
            <span className="neko-banner-cat">
              {rightPart.slice(verMatch.index + verMatch[0].length)}
            </span>
          </>
        ) : isSubtitle ? (
          <span className="neko-banner-sub">{rightPart}</span>
        ) : (
          <span className="neko-banner-cat">{rightPart}</span>
        )}
        <span className="neko-banner-frame">│</span>
      </div>
    )
  }

  return (
    <div key={keyIdx} className="neko-banner-art-grad whitespace-pre leading-[1.22]">
      {body}
    </div>
  )
}

function decisionPillStyle(decision: 'ALLOW' | 'DENY' | 'ERROR'): CSSProperties {
  if (decision === 'ALLOW') {
    return {
      background: 'var(--good-soft)',
      color: 'var(--good)',
      border: '1px solid rgba(14, 165, 122, 0.26)',
    }
  }
  if (decision === 'DENY') {
    return {
      background: 'var(--warn-soft)',
      color: 'var(--warn)',
      border: '1px solid rgba(217, 119, 6, 0.3)',
    }
  }
  return {
    background: 'var(--bad-soft)',
    color: 'var(--bad)',
    border: '1px solid rgba(220, 53, 69, 0.28)',
  }
}

function httpStatusStyle(status: number): CSSProperties {
  if (status >= 500) {
    return {
      background: 'var(--bad-soft)',
      color: 'var(--bad)',
      border: '1px solid rgba(220, 53, 69, 0.28)',
    }
  }
  if (status >= 400) {
    return {
      background: 'var(--warn-soft)',
      color: 'var(--warn)',
      border: '1px solid rgba(217, 119, 6, 0.3)',
    }
  }
  return {
    background: 'var(--good-soft)',
    color: 'var(--good)',
    border: '1px solid rgba(14, 165, 122, 0.26)',
  }
}

export default function EngineLogs({
  engineState,
  engineLogs,
  onRefresh,
  onClearLogs,
  onNotify,
}: Props) {
  const [query, setQuery] = useState('')
  const [levelFilter, setLevelFilter] = useState<FilterMode>('all')
  const [autoScroll, setAutoScroll] = useState<boolean>(readPersistedAutoScroll)
  const [atBottom, setAtBottom] = useState(true)
  const [copied, setCopied] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [copiedRowIdx, setCopiedRowIdx] = useState<number | null>(null)
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)
  const logBoxRef = useRef<HTMLDivElement | null>(null)

  const toggleAutoScroll = () => {
    setAutoScroll((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(AUTO_SCROLL_KEY, next ? '1' : '0')
      } catch {
        // ignore storage errors
      }
      return next
    })
  }

  const { items, errCount, warnCount, toolCount } = useMemo(() => {
    const out: RenderItem[] = []
    let errs = 0
    let warns = 0
    let tools = 0
    let bannerBuf: { index: number; rawLines: string[]; lines: string[] } | null = null

    const flushBanner = () => {
      if (bannerBuf) {
        out.push({ kind: 'banner', ...bannerBuf })
        bannerBuf = null
      }
    }

    engineLogs.forEach((line, idx) => {
      if (isBannerLine(line)) {
        const { body } = stripStreamPrefix(line)
        if (!bannerBuf) {
          bannerBuf = { index: idx, rawLines: [line], lines: [body] }
        } else {
          bannerBuf.rawLines.push(line)
          bannerBuf.lines.push(body)
        }
        return
      }
      flushBanner()
      const parsed = parseEngineLogLine(line, idx)
      if (!parsed.isStartupNotice) {
        if (parsed.level === 'err') errs++
        if (parsed.level === 'warn') warns++
      }
      if (parsed.loggerShort === 'TOOL') tools++
      out.push(parsed)
    })
    flushBanner()

    return { items: out, errCount: errs, warnCount: warns, toolCount: tools }
  }, [engineLogs])

  const filteredItems = useMemo(() => {
    const q = query.trim().toLowerCase()
    return items.filter((item) => {
      if (item.kind === 'banner') {
        if (levelFilter !== 'all') return false
        if (!q) return true
        return item.rawLines.some((l) => l.toLowerCase().includes(q))
      }
      if (levelFilter === 'warn') {
        if (item.isStartupNotice || (item.level !== 'err' && item.level !== 'warn')) return false
      } else if (levelFilter === 'info') {
        if (item.level !== 'info' && item.level !== 'ok' && !item.isStartupNotice) return false
      } else if (levelFilter === 'tool') {
        if (item.loggerShort !== 'TOOL') return false
      }
      if (!q) return true
      return item.raw.toLowerCase().includes(q)
    })
  }, [items, query, levelFilter])

  const filteredRawLines = useMemo(() => {
    const lines: string[] = []
    for (const item of filteredItems) {
      if (item.kind === 'banner') {
        lines.push(...item.rawLines)
      } else {
        lines.push(item.raw)
      }
    }
    return lines
  }, [filteredItems])

  useEffect(() => {
    if (autoScroll && logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight
      setAtBottom(true)
    }
  }, [filteredItems.length, autoScroll])

  const handleScroll = () => {
    const el = logBoxRef.current
    if (!el) return
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 32
    setAtBottom(nearBottom)
  }

  const scrollToBottom = () => {
    const el = logBoxRef.current
    if (!el) return
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    setAtBottom(true)
  }

  const copyAll = async () => {
    if (filteredRawLines.length === 0) return
    await navigator.clipboard.writeText(filteredRawLines.join('\n'))
    setCopied(true)
    onNotify('ok', `已复制 ${filteredRawLines.length} 行引擎日志`)
    window.setTimeout(() => setCopied(false), 1800)
  }

  const copySingleLine = async (raw: string, rowIdx: number) => {
    await navigator.clipboard.writeText(raw)
    setCopiedRowIdx(rowIdx)
    onNotify('ok', '已复制该行日志')
    window.setTimeout(() => {
      setCopiedRowIdx((cur) => (cur === rowIdx ? null : cur))
    }, 1400)
  }

  const issueCount = errCount + warnCount

  return (
    <div className="flex h-full flex-col gap-3.5 pb-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="m-0 text-[18px] font-extrabold tracking-tight">引擎运行日志</h1>
            <span
              className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold"
              style={{
                background: engineState.running ? 'var(--good-soft)' : 'var(--surface-soft)',
                color: engineState.running ? 'var(--good)' : 'var(--muted)',
              }}
            >
              <span
                className="h-1.5 w-1.5 rounded-full"
                style={{
                  background: engineState.running ? 'var(--good)' : 'var(--muted)',
                }}
              />
              {engineState.running ? `PID ${engineState.pid} 运行中` : '已停止'}
            </span>
          </div>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            Python MCP 核心引擎实时运行输出、工具调用与请求记录
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            disabled={syncing}
            onClick={() => {
              if (syncing) return
              setSyncing(true)
              onRefresh()
              window.setTimeout(() => setSyncing(false), 380)
            }}
            className="neko-btn neko-btn-soft"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? 'animate-spin' : ''}`} />{' '}
            {syncing ? '同步中' : '同步'}
          </button>
          <button
            onClick={copyAll}
            disabled={filteredRawLines.length === 0}
            className="neko-btn neko-btn-soft"
          >
            {copied ? (
              <Check className="h-3.5 w-3.5" style={{ color: 'var(--good)' }} />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
            复制日志
          </button>
          <button
            onClick={() =>
              setConfirmState({
                title: '确认清空引擎日志控制台？',
                description: `将清空当前界面中显示的 ${engineLogs.length} 行实时输出（不影响本地 logs/server.log 文件记录）。`,
                confirmLabel: '确认清屏',
                tone: 'warn',
                onConfirm: () => {
                  onClearLogs()
                  onNotify('ok', '已清空引擎日志控制台')
                },
              })
            }
            disabled={engineLogs.length === 0}
            className="neko-btn neko-btn-soft"
            style={{ color: 'var(--bad)' }}
          >
            <Trash2 className="h-3.5 w-3.5" /> 清屏
          </button>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="neko-card flex flex-wrap items-center gap-2.5 py-2.5 px-3.5">
        <div className="relative flex-1 min-w-[200px]">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5"
            style={{ color: 'var(--muted)' }}
          />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="过滤关键词（如工具名、HTTP、OAuth、ERROR）..."
            className="neko-input neko-input-with-icon w-full"
          />
        </div>

        <div className="neko-modes">
          <button aria-pressed={levelFilter === 'all'} onClick={() => setLevelFilter('all')}>
            全部 ({engineLogs.length})
          </button>
          <button aria-pressed={levelFilter === 'tool'} onClick={() => setLevelFilter('tool')}>
            工具{toolCount > 0 ? ` (${toolCount})` : ''}
          </button>
          <button aria-pressed={levelFilter === 'info'} onClick={() => setLevelFilter('info')}>
            INFO
          </button>
          <button aria-pressed={levelFilter === 'warn'} onClick={() => setLevelFilter('warn')}>
            异常{issueCount > 0 ? ` (${issueCount})` : ''}
          </button>
        </div>

        <div
          className="flex items-center gap-2 text-xs font-medium"
          style={{ color: 'var(--muted)' }}
          data-tooltip-title="日志自动滚动"
          data-tooltip={"开启后有新日志时自动滚至底部。\n注：关闭后会记住当前偏好，切换页面返回也不会重置。"}
        >
          <button
            type="button"
            role="switch"
            aria-label="自动滚底"
            aria-checked={autoScroll}
            onClick={toggleAutoScroll}
            className="neko-switch"
          >
            <span />
          </button>
          <span
            role="button"
            tabIndex={-1}
            onClick={toggleAutoScroll}
            className="cursor-pointer select-none"
          >
            自动滚底
          </span>
        </div>
      </div>

      {/* Full-Height Structured Log Console */}
      <div id="tour-engine-console" className="neko-card flex min-h-0 flex-1 flex-col p-3.5">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <div
              className="flex h-6 w-6 items-center justify-center rounded-lg shrink-0"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <TerminalIcon className="h-3.5 w-3.5" />
            </div>
            <span className="text-[13px] font-bold">控制台输出</span>
            <span className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
              {filteredRawLines.length} 条
            </span>
            {errCount > 0 && (
              <button
                type="button"
                onClick={() => setLevelFilter((cur) => (cur === 'warn' ? 'all' : 'warn'))}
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
                onClick={() => setLevelFilter((cur) => (cur === 'warn' ? 'all' : 'warn'))}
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
          {engineState.last_error && (
            <span className="font-semibold" style={{ color: 'var(--bad)' }}>
              {engineState.last_error}
            </span>
          )}
        </div>

        <div className="relative flex min-h-0 flex-1 flex-col">
          <div
            ref={logBoxRef}
            onScroll={handleScroll}
            className="neko-subbox flex-1 overflow-y-auto px-2 py-2 select-text"
          >
            {filteredItems.length === 0 ? (
              <div
                className="flex h-full flex-col items-center justify-center gap-2 text-xs"
                style={{ color: 'var(--muted)' }}
              >
                <TerminalIcon className="h-5 w-5 opacity-45" />
                <div>
                  {engineLogs.length === 0
                    ? '暂无引擎运行日志...'
                    : '当前筛选条件下暂无匹配的引擎日志'}
                </div>
                {engineLogs.length > 0 && (levelFilter !== 'all' || query.trim() !== '') && (
                  <button
                    type="button"
                    onClick={() => {
                      setLevelFilter('all')
                      setQuery('')
                    }}
                    className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                  >
                    重置筛选
                  </button>
                )}
              </div>
            ) : (
              <div className="space-y-1">
                {filteredItems.map((item) => {
                  if (item.kind === 'banner') {
                    return (
                      <div
                        key={`banner-${item.index}`}
                        className="neko-engine-banner group relative my-1 overflow-x-auto px-2 py-1"
                      >
                        <div className="mono text-[11px] pr-7">
                          {item.lines.map((body, bIdx) => renderBannerLine(body, bIdx))}
                        </div>
                        <button
                          type="button"
                          onClick={() => copySingleLine(item.lines.join('\n'), item.index)}
                          className="absolute right-1.5 top-1.5 z-10 rounded-md p-1 opacity-0 transition group-hover:opacity-100 hover:bg-[var(--surface-strong)]"
                          style={{
                            color: copiedRowIdx === item.index ? 'var(--good)' : 'var(--muted)',
                          }}
                          data-tooltip="复制启动横幅信息"
                        >
                          {copiedRowIdx === item.index ? (
                            <Check className="h-3 w-3" />
                          ) : (
                            <Copy className="h-3 w-3" />
                          )}
                        </button>
                      </div>
                    )
                  }

                  const badge = levelBadgeStyle(item.level)
                  const timeTooltip = item.fullTime
                    ? `${item.fullTime}${item.stream ? ` · ${item.stream}` : ''}`
                    : undefined

                  return (
                    <div
                      key={item.index}
                      className={`neko-log-row is-${item.level} group relative flex items-start gap-2 rounded-lg px-2.5 py-1.5 text-[11.5px] leading-[1.55]`}
                    >
                      {/* Time column */}
                      {item.timeLabel && (
                        <span
                          className="mono shrink-0 pt-[1px] text-[10.5px] tabular-nums"
                          style={{ color: 'var(--muted)', minWidth: '54px' }}
                          data-tooltip={timeTooltip}
                        >
                          {item.timeLabel}
                        </span>
                      )}

                      {/* Level badge */}
                      <span
                        className={`mono shrink-0 mt-[1px] inline-flex items-center justify-center rounded px-1.5 py-[1px] text-[9.5px] font-bold tracking-wider ${
                          item.level === 'info' ? 'neko-log-badge-info' : ''
                        }`}
                        style={
                          item.level === 'info'
                            ? { minWidth: '34px' }
                            : {
                                background: badge.bg,
                                color: badge.color,
                                border: badge.border,
                                minWidth: '34px',
                              }
                        }
                      >
                        {item.levelText}
                      </span>

                      {/* Logger source chip */}
                      {item.loggerShort && (
                        <span
                          className="mono shrink-0 mt-[1px] inline-flex items-center justify-center rounded px-1.5 py-[1px] text-[9.5px] font-semibold"
                          style={{
                            background: 'var(--surface-strong)',
                            color: 'var(--muted)',
                            border: '1px solid var(--line)',
                            minWidth: '46px',
                          }}
                          data-tooltip={item.loggerFull || undefined}
                        >
                          {item.loggerShort}
                        </span>
                      )}

                      {/* Structured message body */}
                      <div className="min-w-0 flex-1 pr-6">
                        {item.toolDecision && item.toolName ? (
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span
                              className="mono inline-flex items-center rounded px-1.5 py-[1px] text-[9.5px] font-bold"
                              style={decisionPillStyle(item.toolDecision)}
                            >
                              {item.toolDecision}
                            </span>
                            <span
                              className="mono font-semibold break-words"
                              style={{ color: 'var(--ink)' }}
                            >
                              {item.toolName}
                            </span>
                            {item.metaChips.map((chip, cIdx) => (
                              <span
                                key={cIdx}
                                className="mono inline-flex items-center whitespace-nowrap rounded-md px-1.5 py-[1px] text-[10px]"
                                style={{
                                  background: 'var(--surface-strong)',
                                  border: '1px solid var(--line)',
                                  color: 'var(--muted)',
                                }}
                              >
                                {chip}
                              </span>
                            ))}
                            {item.message && (
                              <span
                                className="mono break-words text-[11px]"
                                style={{
                                  color:
                                    item.level === 'err'
                                      ? 'var(--bad)'
                                      : item.level === 'warn'
                                        ? 'var(--warn)'
                                        : 'var(--muted)',
                                }}
                              >
                                {item.message}
                              </span>
                            )}
                          </div>
                        ) : item.httpMethod && item.httpPath && item.httpStatus !== undefined ? (
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span
                              className="mono font-bold"
                              style={{ color: 'var(--accent)' }}
                            >
                              {item.httpMethod}
                            </span>
                            <span className="mono break-words" style={{ color: 'var(--ink)' }}>
                              {item.httpPath}
                            </span>
                            <span
                              className="mono inline-flex items-center rounded px-1.5 py-[1px] text-[10px] font-bold tabular-nums"
                              style={httpStatusStyle(item.httpStatus)}
                            >
                              {item.httpStatus}
                            </span>
                            {item.metaChips.map((chip, cIdx) => (
                              <span
                                key={cIdx}
                                className="mono inline-flex items-center whitespace-nowrap rounded-md px-1.5 py-[1px] text-[10px]"
                                style={{
                                  background: 'var(--surface-strong)',
                                  border: '1px solid var(--line)',
                                  color: 'var(--muted)',
                                }}
                              >
                                {chip}
                              </span>
                            ))}
                            {item.message && (
                              <span
                                className="mono break-words text-[11px]"
                                style={{ color: 'var(--muted)' }}
                              >
                                {item.message}
                              </span>
                            )}
                          </div>
                        ) : (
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
                        )}
                      </div>

                      {/* Hover single-line copy button */}
                      <button
                        type="button"
                        onClick={() => copySingleLine(item.raw, item.index)}
                        className="absolute right-1.5 top-1.5 rounded-md p-1 opacity-0 transition group-hover:opacity-100 hover:bg-[var(--surface-strong)]"
                        style={{
                          color: copiedRowIdx === item.index ? 'var(--good)' : 'var(--muted)',
                        }}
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

          {!atBottom && filteredItems.length > 0 && (
            <button
              type="button"
              onClick={scrollToBottom}
              className="neko-btn neko-btn-primary absolute bottom-3 right-4 z-20 py-1 px-2.5 text-[11px] shadow-lg"
            >
              <ArrowDown className="h-3 w-3" /> 最新日志
            </button>
          )}
        </div>
      </div>

      <ConfirmModal
        state={confirmState}
        onCancel={() => setConfirmState(null)}
        onConfirm={() => {
          confirmState?.onConfirm()
          setConfirmState(null)
        }}
      />
    </div>
  )
}
