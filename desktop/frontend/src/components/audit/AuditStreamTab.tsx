import { useEffect, useMemo, useState, type MutableRefObject } from 'react'
import { Calendar, ChevronDown, ChevronRight, Loader2, Search } from 'lucide-react'
import type { AuditDateEntry, AuditEvent } from '../../types'
import { backend } from '../../wailsBridge'
import NekoSelect from '../NekoSelect'
import { formatBytes, formatLocalDateTime, formatLocalTime, getLocalTodayStr } from './auditHelpers'

interface Props {
  events: AuditEvent[]
  onNotify: (type: 'ok' | 'err', text: string) => void
  refreshRef: MutableRefObject<(() => Promise<void>) | null>
}

export default function AuditStreamTab({ events, onNotify, refreshRef }: Props) {
  const [query, setQuery] = useState('')
  const [moduleFilter, setModuleFilter] = useState('all')
  const [decisionFilter, setDecisionFilter] = useState('all')
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [auditToday, setAuditToday] = useState<string>(() => getLocalTodayStr())
  const [auditDates, setAuditDates] = useState<AuditDateEntry[]>([])
  const [selectedAuditDate, setSelectedAuditDate] = useState<string>('')
  const [historicalEvents, setHistoricalEvents] = useState<AuditEvent[]>([])
  const [loadingAuditDate, setLoadingAuditDate] = useState(false)

  const loadAuditDates = async () => {
    if (!backend.isAvailable()) return
    try {
      const res = await backend.getAuditDates()
      const today = res.today || getLocalTodayStr()
      setAuditToday(today)
      setAuditDates(res.dates ?? [])
      setSelectedAuditDate((prev) => prev || today)
    } catch {}
  }

  const loadAuditForDate = async (dateStr: string) => {
    if (!backend.isAvailable() || !dateStr) return
    setLoadingAuditDate(true)
    try {
      const evs = await backend.getAuditByDate(dateStr, 500, '', '')
      setHistoricalEvents([...evs].reverse())
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setLoadingAuditDate(false)
    }
  }

  useEffect(() => { void loadAuditDates() }, [])

  const effectiveAuditDate = selectedAuditDate || auditToday
  const isViewingToday = effectiveAuditDate === auditToday

  useEffect(() => {
    setExpandedId(null)
    if (isViewingToday) return
    void loadAuditForDate(effectiveAuditDate)
  }, [effectiveAuditDate, isViewingToday])

  useEffect(() => {
    refreshRef.current = async () => {
      await loadAuditDates()
      if (!isViewingToday) {
        await loadAuditForDate(effectiveAuditDate)
      } else {
        await new Promise((r) => window.setTimeout(r, 220))
      }
    }
    return () => { refreshRef.current = null }
  }, [effectiveAuditDate, isViewingToday])

  const activeStreamEvents = isViewingToday ? events : historicalEvents

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return activeStreamEvents.filter((e) => {
      if (moduleFilter !== 'all' && e.module !== moduleFilter) return false
      if (decisionFilter === 'ERROR') {
        const isErr = e.decision === 'ALLOW' && e.status !== 'OK' && e.status !== 'ROTATED'
        if (!isErr) return false
      } else if (decisionFilter !== 'all' && e.decision !== decisionFilter) {
        return false
      }
      if (!q) return true
      return (
        e.tool.toLowerCase().includes(q) ||
        e.module.toLowerCase().includes(q) ||
        e.status.toLowerCase().includes(q) ||
        e.message.toLowerCase().includes(q) ||
        JSON.stringify(e.args).toLowerCase().includes(q)
      )
    })
  }, [activeStreamEvents, query, moduleFilter, decisionFilter])

  const selectedDateMeta = useMemo(
    () => auditDates.find((d) => d.date === effectiveAuditDate) ?? null,
    [auditDates, effectiveAuditDate],
  )

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <div className="neko-card flex shrink-0 flex-wrap items-center gap-2 py-2.5 px-3.5">
        <div className="relative flex-1 min-w-[180px]">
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
        <NekoSelect<string>
          value={effectiveAuditDate}
          onChange={(val) => setSelectedAuditDate(val)}
          ariaLabel="按日期切换审计日志"
          icon={
            <Calendar
              className="h-3.5 w-3.5"
              style={{ color: isViewingToday ? 'var(--accent)' : 'var(--warn)' }}
            />
          }
          data-tooltip={
            selectedDateMeta
              ? `日志文件: ${selectedDateMeta.filename} (${formatBytes(selectedDateMeta.size_bytes)})`
              : '按日期切换本地审计日志文件'
          }
          style={{ minWidth: 184 }}
          options={
            auditDates.length === 0
              ? [{ value: auditToday, label: `今天 (${auditToday})` }]
              : auditDates.map((d) => {
                  const displayCount = d.is_today
                    ? Math.max(d.count, events.length)
                    : d.count
                  const label = d.is_today
                    ? `${d.date} (${displayCount})`
                    : d.is_legacy
                      ? `${d.filename} (${d.count})`
                      : `${d.date} (${d.count})`
                  return {
                    value: d.date,
                    label,
                    badge: d.is_today ? '今天' : d.is_legacy ? '历史归档' : undefined,
                  }
                })
          }
        />
        <NekoSelect<string>
          value={moduleFilter}
          onChange={(val) => setModuleFilter(val)}
          ariaLabel="按模块筛选审计日志"
          style={{ minWidth: 124 }}
          options={[
            { value: 'all', label: '全部模块' },
            { value: 'filesystem', label: 'filesystem' },
            { value: 'terminal', label: 'terminal' },
            { value: 'gui', label: 'gui' },
            { value: 'browser', label: 'browser' },
            { value: 'system', label: 'system' },
            { value: 'security', label: 'security' },
          ]}
        />
        <div className="neko-modes">
          {['all', 'ALLOW', 'DENY', 'ERROR'].map((d) => (
            <button
              key={d}
              aria-pressed={decisionFilter === d}
              onClick={() => setDecisionFilter(d)}
            >
              {d === 'all' ? '全部' : d === 'ALLOW' ? '放行' : d === 'DENY' ? '拦截' : '异常'}
            </button>
          ))}
        </div>
      </div>

      {!isViewingToday && (
        <div
          className="neko-subbox flex shrink-0 flex-wrap items-center justify-between gap-2 px-3.5 py-2 text-xs"
          style={{ borderColor: 'var(--line-strong)' }}
        >
          <div className="flex flex-wrap items-center gap-2" style={{ color: 'var(--muted)' }}>
            <span
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
              style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
            >
              历史日志只读
            </span>
            <span>
              当前查看{' '}
              <strong style={{ color: 'var(--ink)' }}>
                {selectedDateMeta?.is_legacy
                  ? `历史归档 (${selectedDateMeta.filename})`
                  : effectiveAuditDate}
              </strong>
              {selectedDateMeta && !selectedDateMeta.is_legacy
                ? ` · ${selectedDateMeta.filename} (${formatBytes(selectedDateMeta.size_bytes)})`
                : ''}
              ，实时推送已暂停混入
            </span>
          </div>
          <button
            type="button"
            onClick={() => setSelectedAuditDate(auditToday)}
            className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
          >
            返回今日实时流
          </button>
        </div>
      )}

      <div className="neko-card relative flex min-h-0 flex-1 flex-col overflow-hidden p-0">
        {loadingAuditDate && <div className="neko-loading-bar" />}
        <div
          className="grid shrink-0 grid-cols-12 px-4 py-2.5 text-[11px] font-bold uppercase tracking-wider"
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

        <div className={filtered.length === 0 ? 'flex min-h-0 flex-1 flex-col items-center justify-center p-4' : 'min-h-0 flex-1 overflow-y-auto p-1.5 space-y-1'}>
          {loadingAuditDate && filtered.length === 0 ? (
            <div className="flex items-center justify-center gap-2 py-12 text-xs" style={{ color: 'var(--muted)' }}>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              <span>正在加载 {effectiveAuditDate} 的审计日志...</span>
            </div>
          ) : filtered.length === 0 ? (
            <div className="py-12 text-center text-xs" style={{ color: 'var(--muted)' }}>
              {isViewingToday ? '今日暂无匹配的审计记录' : `${effectiveAuditDate} 暂无匹配的审计记录`}
            </div>
          ) : (
            filtered.map((ev) => {
              const expanded = expandedId === ev.id
              const isDeny = ev.decision === 'DENY'
              const isError = !isDeny && ev.status !== 'OK' && ev.status !== 'ROTATED'
              return (
                <div
                  key={ev.id}
                  className="rounded-xl overflow-hidden transition"
                  style={{
                    border: expanded
                      ? '1px solid var(--line-strong)'
                      : isDeny
                        ? '1px solid rgba(220, 53, 69, 0.24)'
                        : isError
                          ? '1px solid rgba(217, 119, 6, 0.28)'
                          : '1px solid transparent',
                    background: isDeny
                      ? 'var(--bad-soft)'
                      : isError
                        ? 'var(--warn-soft)'
                        : expanded
                          ? 'var(--accent-soft)'
                          : 'transparent',
                  }}
                >
                  <button
                    onClick={() => setExpandedId(expanded ? null : ev.id)}
                    className="grid w-full grid-cols-12 items-center px-3 py-2 text-left text-xs transition hover:opacity-90"
                  >
                    <div
                      className="col-span-2 flex items-center gap-1.5 mono text-[11px]"
                      style={{ color: 'var(--muted)' }}
                      data-tooltip={formatLocalDateTime(ev.timestamp)}
                    >
                      {expanded ? (
                        <ChevronDown className="h-3 w-3 shrink-0" />
                      ) : (
                        <ChevronRight className="h-3 w-3 shrink-0" />
                      )}
                      {formatLocalTime(ev.timestamp)}
                    </div>
                    <div className="col-span-2 flex items-center gap-1.5 min-w-0">
                      <span
                        className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-bold"
                        style={{
                          background: isDeny
                            ? 'var(--bad-soft)'
                            : isError
                              ? 'var(--warn-soft)'
                              : 'var(--good-soft)',
                          color: isDeny
                            ? 'var(--bad)'
                            : isError
                              ? 'var(--warn)'
                              : 'var(--good)',
                        }}
                      >
                        {isError ? 'ERROR' : ev.decision}
                      </span>
                      <span
                        className="truncate text-[11px]"
                        style={{
                          color: isDeny
                            ? 'var(--bad)'
                            : isError
                              ? 'var(--warn)'
                              : 'var(--muted)',
                          fontWeight: isDeny || isError ? 600 : 400,
                        }}
                        data-tooltip={ev.status}
                      >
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
                        完整时间:{' '}
                        <span className="mono">{formatLocalDateTime(ev.timestamp)}</span>
                      </div>
                      {ev.message && (
                        <div
                          style={{
                            color: isDeny
                              ? 'var(--bad)'
                              : isError
                                ? 'var(--warn)'
                                : 'var(--ink)',
                          }}
                        >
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
