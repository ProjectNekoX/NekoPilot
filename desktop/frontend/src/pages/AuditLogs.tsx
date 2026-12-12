import { useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, RefreshCw, Search } from 'lucide-react'
import type { AuditEvent } from '../types'

interface Props {
  events: AuditEvent[]
  onReload: () => void
}

function formatLocalTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso.slice(11, 19)
  }
  return d.toLocaleTimeString('zh-CN', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function formatLocalDateTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso
  }
  return d.toLocaleString('zh-CN', {
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export default function AuditLogs({ events, onReload }: Props) {
  const [query, setQuery] = useState('')
  const [moduleFilter, setModuleFilter] = useState('all')
  const [decisionFilter, setDecisionFilter] = useState('all')
  const [expandedId, setExpandedId] = useState<string | null>(null)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return events.filter((e) => {
      if (moduleFilter !== 'all' && e.module !== moduleFilter) return false
      if (decisionFilter !== 'all' && e.decision !== decisionFilter) return false
      if (!q) return true
      return (
        e.tool.toLowerCase().includes(q) ||
        e.module.toLowerCase().includes(q) ||
        e.status.toLowerCase().includes(q) ||
        e.message.toLowerCase().includes(q) ||
        JSON.stringify(e.args).toLowerCase().includes(q)
      )
    })
  }, [events, query, moduleFilter, decisionFilter])

  return (
    <div className="space-y-3.5 pb-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">实时审计日志流</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            经本机隔离管理口 (127.0.0.1:8766 SSE) 实时同步每次工具调用与沙箱拦截记录（已自动换算为本地时间）
          </p>
        </div>
        <button onClick={onReload} className="neko-btn neko-btn-soft">
          <RefreshCw className="h-3.5 w-3.5" /> 刷新
        </button>
      </div>

      {/* Filters */}
      <div className="neko-card flex flex-wrap items-center gap-2 py-2.5 px-3.5">
        <div className="relative flex-1 min-w-[200px]">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5"
            style={{ color: 'var(--muted)' }}
          />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索工具名、脱敏参数、违规说明..."
            className="neko-input neko-input-with-icon w-full"
          />
        </div>
        <select
          value={moduleFilter}
          onChange={(e) => setModuleFilter(e.target.value)}
          className="neko-select"
        >
          <option value="all">全部模块</option>
          <option value="filesystem">filesystem</option>
          <option value="terminal">terminal</option>
          <option value="gui">gui</option>
          <option value="system">system</option>
          <option value="security">security</option>
        </select>
        <div className="neko-modes">
          {['all', 'ALLOW', 'DENY'].map((d) => (
            <button
              key={d}
              aria-pressed={decisionFilter === d}
              onClick={() => setDecisionFilter(d)}
            >
              {d === 'all' ? '全部' : d === 'ALLOW' ? '放行' : '拦截'}
            </button>
          ))}
        </div>
      </div>

      {/* Audit Table Card */}
      <div className="neko-card overflow-hidden p-0">
        <div
          className="grid grid-cols-12 px-4 py-2.5 text-[11px] font-bold uppercase tracking-wider"
          style={{
            background: 'var(--surface-soft)',
            borderBottom: '1px solid var(--line)',
            color: 'var(--muted)',
          }}
        >
          <div className="col-span-2">本地时间</div>
          <div className="col-span-2">判定 / 状态</div>
          <div className="col-span-2">模块</div>
          <div className="col-span-3">工具</div>
          <div className="col-span-2">调用方</div>
          <div className="col-span-1 text-right">耗时</div>
        </div>

        <div className="max-h-[58vh] overflow-y-auto">
          {filtered.length === 0 ? (
            <div className="py-12 text-center text-xs" style={{ color: 'var(--muted)' }}>
              暂无匹配的审计记录
            </div>
          ) : (
            filtered.map((ev) => {
              const expanded = expandedId === ev.id
              const isDeny = ev.decision === 'DENY'
              return (
                <div
                  key={ev.id}
                  style={{
                    borderBottom: '1px solid var(--line)',
                    background: isDeny ? 'var(--bad-soft)' : 'transparent',
                  }}
                >
                  <button
                    onClick={() => setExpandedId(expanded ? null : ev.id)}
                    className="grid w-full grid-cols-12 items-center px-4 py-2.5 text-left text-xs transition hover:opacity-90"
                  >
                    <div
                      className="col-span-2 flex items-center gap-1.5 mono text-[11px]"
                      style={{ color: 'var(--muted)' }}
                      title={formatLocalDateTime(ev.timestamp)}
                    >
                      {expanded ? (
                        <ChevronDown className="h-3 w-3 shrink-0" />
                      ) : (
                        <ChevronRight className="h-3 w-3 shrink-0" />
                      )}
                      {formatLocalTime(ev.timestamp)}
                    </div>
                    <div className="col-span-2 flex items-center gap-1.5">
                      <span
                        className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                        style={{
                          background: isDeny ? 'var(--bad-soft)' : 'var(--good-soft)',
                          color: isDeny ? 'var(--bad)' : 'var(--good)',
                        }}
                      >
                        {ev.decision}
                      </span>
                      <span className="truncate text-[11px]" style={{ color: 'var(--muted)' }}>
                        {ev.status}
                      </span>
                    </div>
                    <div className="col-span-2 mono font-medium">{ev.module}</div>
                    <div
                      className="col-span-3 truncate mono font-semibold"
                      style={{ color: 'var(--accent)' }}
                    >
                      {ev.tool}
                    </div>
                    <div className="col-span-2 truncate" style={{ color: 'var(--muted)' }}>
                      {ev.client_id}
                    </div>
                    <div
                      className="col-span-1 text-right mono"
                      style={{ color: 'var(--muted)' }}
                    >
                      {ev.duration_ms.toFixed(0)}ms
                    </div>
                  </button>
                  {expanded && (
                    <div
                      className="px-6 py-3 text-xs space-y-2"
                      style={{
                        borderTop: '1px solid var(--line)',
                        background: 'var(--surface-soft)',
                      }}
                    >
                      <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                        完整时间: <span className="mono">{formatLocalDateTime(ev.timestamp)}</span>
                      </div>
                      {ev.message && (
                        <div style={{ color: isDeny ? 'var(--bad)' : 'var(--ink)' }}>
                          <span style={{ color: 'var(--muted)' }}>说明: </span>
                          {ev.message}
                        </div>
                      )}
                      <div>
                        <div className="mb-1 text-[11px]" style={{ color: 'var(--muted)' }}>
                          脱敏入参 (Sanitized Args):
                        </div>
                        <pre className="neko-subbox mono m-0 overflow-x-auto p-2.5 text-[11px]">
                          {JSON.stringify(ev.args, null, 2)}
                        </pre>
                      </div>
                    </div>
                  )}
                </div>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
