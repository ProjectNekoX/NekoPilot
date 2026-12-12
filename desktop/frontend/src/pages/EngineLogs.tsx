import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Copy, RefreshCw, Search, Terminal as TerminalIcon, Trash2 } from 'lucide-react'
import type { EngineState } from '../types'

interface Props {
  engineState: EngineState
  engineLogs: string[]
  onRefresh: () => void
  onClearLogs: () => void
  onNotify: (type: 'ok' | 'err', text: string) => void
}

function classifyLogLine(line: string): 'error' | 'warn' | 'info' | 'other' {
  const upper = line.toUpperCase()
  if (
    upper.includes('[ERROR]') ||
    upper.includes('[CRITICAL]') ||
    upper.includes('TRACEBACK (MOST RECENT CALL LAST)') ||
    /\b(ERROR|CRITICAL):/.test(upper)
  ) {
    return 'error'
  }
  if (upper.includes('[WARNING]') || upper.includes('[WARN]') || /\bWARNING:/.test(upper)) {
    return 'warn'
  }
  if (upper.includes('[INFO]')) {
    return 'info'
  }
  return 'other'
}

export default function EngineLogs({
  engineState,
  engineLogs,
  onRefresh,
  onClearLogs,
  onNotify,
}: Props) {
  const [query, setQuery] = useState('')
  const [levelFilter, setLevelFilter] = useState<'all' | 'info' | 'warn'>('all')
  const [autoScroll, setAutoScroll] = useState(true)
  const [copied, setCopied] = useState(false)
  const bottomRef = useRef<HTMLDivElement | null>(null)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return engineLogs.filter((line) => {
      const level = classifyLogLine(line)
      if (levelFilter === 'warn') {
        if (level !== 'error' && level !== 'warn') {
          return false
        }
      } else if (levelFilter === 'info') {
        if (level !== 'info') return false
      }
      if (!q) return true
      return line.toLowerCase().includes(q)
    })
  }, [engineLogs, query, levelFilter])

  useEffect(() => {
    if (autoScroll && bottomRef.current) {
      bottomRef.current.scrollIntoView({ behavior: 'smooth' })
    }
  }, [filtered.length, autoScroll])

  const copyAll = async () => {
    await navigator.clipboard.writeText(filtered.join('\n'))
    setCopied(true)
    onNotify('ok', `已复制 ${filtered.length} 行引擎日志`)
    window.setTimeout(() => setCopied(false), 1800)
  }

  return (
    <div className="flex h-full flex-col gap-3.5 pb-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2.5">
            <h1 className="m-0 text-[18px] font-extrabold tracking-tight">引擎运行日志</h1>
            <span
              className="rounded-full px-2.5 py-0.5 text-[11px] font-bold"
              style={{
                background: engineState.running ? 'var(--good-soft)' : 'var(--surface-soft)',
                color: engineState.running ? 'var(--good)' : 'var(--muted)',
              }}
            >
              {engineState.running ? `PID ${engineState.pid} 运行中` : '已停止'}
            </span>
          </div>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            Python MCP 核心引擎标准输出与错误流实时监控（stdout / stderr）
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button onClick={onRefresh} className="neko-btn neko-btn-soft">
            <RefreshCw className="h-3.5 w-3.5" /> 同步
          </button>
          <button
            onClick={copyAll}
            disabled={filtered.length === 0}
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
            onClick={onClearLogs}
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
            placeholder="过滤关键词（如 HTTP、Session、OAuth、ERROR）..."
            className="neko-input neko-input-with-icon w-full"
          />
        </div>

        <div className="neko-modes">
          <button aria-pressed={levelFilter === 'all'} onClick={() => setLevelFilter('all')}>
            全部 ({engineLogs.length})
          </button>
          <button aria-pressed={levelFilter === 'info'} onClick={() => setLevelFilter('info')}>
            INFO
          </button>
          <button aria-pressed={levelFilter === 'warn'} onClick={() => setLevelFilter('warn')}>
            警告 / 错误
          </button>
        </div>

        <label className="flex items-center gap-2 text-xs font-medium cursor-pointer" style={{ color: 'var(--muted)' }}>
          <button
            type="button"
            role="switch"
            aria-checked={autoScroll}
            onClick={() => setAutoScroll((v) => !v)}
            className="neko-switch"
          >
            <span />
          </button>
          <span>自动滚底</span>
        </label>
      </div>

      {/* Full-Height Log Console */}
      <div className="neko-card flex min-h-0 flex-1 flex-col p-3.5">
        <div className="mb-2 flex items-center justify-between text-xs">
          <div className="flex items-center gap-2 font-bold">
            <TerminalIcon className="h-4 w-4" style={{ color: 'var(--accent)' }} />
            <span>控制台输出</span>
          </div>
          {engineState.last_error && (
            <span className="font-semibold" style={{ color: 'var(--bad)' }}>
              {engineState.last_error}
            </span>
          )}
        </div>

        <div
          className="neko-subbox mono flex-1 overflow-y-auto p-3.5 text-[11.5px] leading-relaxed select-text space-y-1"
          style={{ color: 'var(--ink)' }}
        >
          {filtered.length === 0 ? (
            <div style={{ color: 'var(--muted)' }}>暂无匹配的引擎日志...</div>
          ) : (
            filtered.map((line, i) => {
              const level = classifyLogLine(line)
              return (
                <div
                  key={i}
                  className="break-all"
                  style={{
                    color:
                      level === 'error'
                        ? 'var(--bad)'
                        : level === 'warn'
                          ? 'var(--warn)'
                          : 'var(--ink)',
                  }}
                >
                  {line}
                </div>
              )
            })
          )}
          <div ref={bottomRef} />
        </div>
      </div>
    </div>
  )
}
