import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  KeyRound,
  ListChecks,
  Loader2,
  Lock,
  PauseCircle,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  SkipForward,
  Square,
  Terminal,
  XCircle,
} from 'lucide-react'
import type {
  AutomationSafetySnapshot,
  WorkflowStep,
  WorkflowTask,
  WorkflowTemplate,
} from '../types'
import { backend } from '../wailsBridge'

interface Props {
  onNotify: (type: 'ok' | 'err', text: string) => void
  onWaitingCountChange?: (count: number) => void
}

type FilterKey = 'ALL' | 'WAITING' | 'ACTIVE' | 'COMPLETED' | 'FAILED' | 'CANCELLED'

const ACTIVE_STATUSES = new Set(['CREATED', 'PLANNING', 'READY', 'RUNNING', 'VERIFYING', 'RECOVERING'])

function statusStyle(status: string): { label: string; bg: string; fg: string } {
  switch (status) {
    case 'COMPLETED':
      return { label: '已完成', bg: 'var(--good-soft)', fg: 'var(--good)' }
    case 'RUNNING':
      return { label: '执行中', bg: 'var(--accent-soft)', fg: 'var(--accent)' }
    case 'VERIFYING':
      return { label: '结果核验', bg: 'var(--accent-soft)', fg: 'var(--accent)' }
    case 'RECOVERING':
      return { label: '异常重试', bg: 'var(--warn-soft)', fg: 'var(--warn)' }
    case 'WAITING':
    case 'NEEDS_CONFIRMATION':
      return { label: '等待确认', bg: 'var(--warn-soft)', fg: 'var(--warn)' }
    case 'FAILED':
      return { label: '执行失败', bg: 'var(--bad-soft)', fg: 'var(--bad)' }
    case 'CANCELLED':
      return { label: '已取消', bg: 'var(--surface-soft)', fg: 'var(--muted)' }
    case 'SKIPPED':
      return { label: '幂等跳过', bg: 'var(--good-soft)', fg: 'var(--good)' }
    case 'READY':
      return { label: '就绪', bg: 'var(--surface-soft)', fg: 'var(--accent)' }
    case 'PENDING':
      return { label: '待执行', bg: 'var(--surface-soft)', fg: 'var(--muted)' }
    default:
      return { label: status || '未知', bg: 'var(--surface-soft)', fg: 'var(--muted)' }
  }
}

function verificationBadgeStyle(status?: string): { label: string; bg: string; fg: string } | null {
  switch (status) {
    case 'SUCCESS':
      return { label: '核验通过', bg: 'var(--good-soft)', fg: 'var(--good)' }
    case 'FAILED':
      return { label: '核验失败', bg: 'var(--bad-soft)', fg: 'var(--bad)' }
    case 'UNCERTAIN':
      return { label: '证据不足', bg: 'var(--warn-soft)', fg: 'var(--warn)' }
    case 'NEEDS_CONFIRMATION':
      return { label: '核验待确认', bg: 'var(--warn-soft)', fg: 'var(--warn)' }
    default:
      return null
  }
}

function riskBadgeStyle(risk?: string): { label: string; bg: string; fg: string } | null {
  switch (risk) {
    case 'IRREVERSIBLE':
    case 'CRITICAL':
      return { label: '不可逆高危', bg: 'var(--bad-soft)', fg: 'var(--bad)' }
    case 'HIGH':
      return { label: '高风险 HIGH', bg: 'var(--bad-soft)', fg: 'var(--bad)' }
    case 'MEDIUM':
      return { label: '中风险', bg: 'var(--warn-soft)', fg: 'var(--warn)' }
    default:
      return null
  }
}

function formatIsoShort(iso?: string | null): string {
  if (!iso) return '--'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return iso
    return d.toLocaleTimeString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

function StepIcon({ status }: { status: string }) {
  switch (status) {
    case 'COMPLETED':
      return <CheckCircle2 className="h-4 w-4 shrink-0" style={{ color: 'var(--good)' }} />
    case 'SKIPPED':
      return <SkipForward className="h-4 w-4 shrink-0" style={{ color: 'var(--good)' }} />
    case 'RUNNING':
      return <Loader2 className="h-4 w-4 shrink-0 animate-spin" style={{ color: 'var(--accent)' }} />
    case 'NEEDS_CONFIRMATION':
      return <AlertTriangle className="h-4 w-4 shrink-0" style={{ color: 'var(--warn)' }} />
    case 'FAILED':
      return <XCircle className="h-4 w-4 shrink-0" style={{ color: 'var(--bad)' }} />
    case 'CANCELLED':
      return <XCircle className="h-4 w-4 shrink-0" style={{ color: 'var(--muted)' }} />
    default:
      return <Clock className="h-4 w-4 shrink-0" style={{ color: 'var(--muted)' }} />
  }
}

export default function Tasks({ onNotify, onWaitingCountChange }: Props) {
  const [tasks, setTasks] = useState<WorkflowTask[]>([])
  const [workflows, setWorkflows] = useState<WorkflowTemplate[]>([])
  const [safety, setSafety] = useState<AutomationSafetySnapshot | null>(null)
  const [selectedId, setSelectedId] = useState<string>('')
  const [detail, setDetail] = useState<WorkflowTask | null>(null)
  const [filter, setFilter] = useState<FilterKey>('ALL')
  const [autoPoll, setAutoPoll] = useState(true)
  const [loading, setLoading] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [showEvents, setShowEvents] = useState(true)

  const onNotifyRef = useRef(onNotify)
  const onWaitingCountChangeRef = useRef(onWaitingCountChange)
  const selectedIdRef = useRef(selectedId)
  const lastWaitingCountRef = useRef<number>(-1)

  useEffect(() => {
    onNotifyRef.current = onNotify
  }, [onNotify])

  useEffect(() => {
    onWaitingCountChangeRef.current = onWaitingCountChange
  }, [onWaitingCountChange])

  useEffect(() => {
    selectedIdRef.current = selectedId
  }, [selectedId])

  const loadList = useCallback(async (opts?: { silent?: boolean }) => {
    if (!backend.isAvailable()) return
    if (!opts?.silent) setLoading(true)
    try {
      const res = await backend.getAutomationTasks('', 60)
      const list = res.tasks || []
      setTasks(list)
      setWorkflows(res.workflows || [])
      setSafety(res.automation || null)
      const waitingCount = list.filter((t) => t.status === 'WAITING').length
      if (waitingCount !== lastWaitingCountRef.current) {
        lastWaitingCountRef.current = waitingCount
        onWaitingCountChangeRef.current?.(waitingCount)
      }
      setSelectedId((prev) => {
        if (prev && list.some((t) => t.task_id === prev)) return prev
        return list[0]?.task_id ?? ''
      })
    } catch (e) {
      if (!opts?.silent) onNotifyRef.current('err', `加载任务列表失败: ${String(e)}`)
    } finally {
      if (!opts?.silent) setLoading(false)
    }
  }, [])

  const loadDetail = useCallback(async (taskId: string) => {
    if (!backend.isAvailable() || !taskId) {
      setDetail(null)
      return
    }
    try {
      const d = await backend.getAutomationTaskDetail(taskId, true)
      setDetail(d)
    } catch {
      // keep previous detail on transient poll error
    }
  }, [])

  useEffect(() => {
    void loadList({ silent: true })
  }, [loadList])

  useEffect(() => {
    if (selectedId) {
      void loadDetail(selectedId)
    } else {
      setDetail(null)
    }
  }, [selectedId, loadDetail])

  useEffect(() => {
    if (!autoPoll) return
    const timer = window.setInterval(() => {
      void loadList({ silent: true })
      const curId = selectedIdRef.current
      if (curId) void loadDetail(curId)
    }, 2000)
    return () => window.clearInterval(timer)
  }, [autoPoll, loadList, loadDetail])

  const filteredTasks = useMemo(() => {
    return tasks.filter((t) => {
      if (filter === 'ALL') return true
      if (filter === 'ACTIVE') return ACTIVE_STATUSES.has(t.status)
      return t.status === filter
    })
  }, [tasks, filter])

  const waitingCount = useMemo(() => tasks.filter((t) => t.status === 'WAITING').length, [tasks])
  const activeCount = useMemo(
    () => tasks.filter((t) => ACTIVE_STATUSES.has(t.status)).length,
    [tasks],
  )

  const pendingIrreversibleStep: WorkflowStep | undefined = useMemo(
    () => detail?.steps?.find((s) => s.status === 'NEEDS_CONFIRMATION'),
    [detail],
  )

  const handleResume = async (taskId: string, confirmIrreversible: boolean) => {
    setActionBusy(true)
    try {
      const updated = await backend.resumeAutomationTask(taskId, confirmIrreversible)
      setDetail(updated)
      onNotify(
        'ok',
        confirmIrreversible ? '已确认不可逆步骤并继续执行任务' : '已从安全断点恢复任务执行',
      )
      await loadList({ silent: true })
      window.setTimeout(() => void loadDetail(taskId), 250)
    } catch (e) {
      onNotify('err', `恢复任务失败: ${String(e)}`)
    } finally {
      setActionBusy(false)
    }
  }

  const handleConfirmAction = async (
    taskId: string,
    stepId: string,
    approve: boolean,
  ) => {
    setActionBusy(true)
    try {
      const updated = await backend.confirmAutomationAction(
        taskId,
        stepId,
        approve,
        approve ? 'Confirmed from NekoPilot Desktop' : 'Denied from NekoPilot Desktop',
      )
      setDetail(updated)
      onNotify(
        'ok',
        approve ? '已确认步骤并继续执行任务' : '已拒绝确认并安全中止任务',
      )
      await loadList({ silent: true })
      window.setTimeout(() => void loadDetail(taskId), 250)
    } catch (e) {
      onNotify('err', `${approve ? '确认继续' : '拒绝取消'}失败: ${String(e)}`)
    } finally {
      setActionBusy(false)
    }
  }

  const handleCancel = async (taskId: string) => {
    setActionBusy(true)
    try {
      const updated = await backend.cancelAutomationTask(taskId, 'Cancelled from NekoPilot Desktop')
      setDetail(updated)
      onNotify('ok', `已取消任务 ${taskId}`)
      await loadList({ silent: true })
      await loadDetail(taskId)
    } catch (e) {
      onNotify('err', `取消任务失败: ${String(e)}`)
    } finally {
      setActionBusy(false)
    }
  }

  const heldKeys = safety?.input_state?.held_keys ?? []
  const heldMouse = safety?.input_state?.held_mouse_buttons ?? []
  const hasHeldInputs = heldKeys.length > 0 || heldMouse.length > 0

  return (
    <div className="flex h-full min-h-[520px] flex-col gap-3.5 pb-2">
      {/* Header & Safety Status */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 flex items-center gap-2 text-[18px] font-extrabold tracking-tight">
            <ListChecks className="h-5 w-5" style={{ color: 'var(--accent)' }} />
            自动化任务中心
          </h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            实时查看 SQLite 持久化工作流进度、步骤日志，并一键确认或中止不可逆操作
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* M0 Safety Telemetry Pills */}
          <span
            className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-bold"
            style={{
              background: safety?.input_lock?.locked ? 'var(--accent-soft)' : 'var(--surface-soft)',
              color: safety?.input_lock?.locked ? 'var(--accent)' : 'var(--muted)',
              border: '1px solid var(--line)',
            }}
          >
            <Lock className="h-3 w-3" />
            {safety?.input_lock?.locked
              ? `输入锁占用: ${safety.input_lock.owner_label || safety.input_lock.owner_task_id}`
              : '桌面输入锁空闲'}
          </span>

          {hasHeldInputs && (
            <span
              className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-bold"
              style={{
                background: 'var(--warn-soft)',
                color: 'var(--warn)',
                border: '1px solid rgba(217,119,6,0.35)',
              }}
            >
              <ShieldAlert className="h-3 w-3" />
              按住键鼠: {[...heldKeys, ...heldMouse].join(', ')}
            </span>
          )}

          <button
            type="button"
            onClick={() => setAutoPoll((v) => !v)}
            className="neko-btn neko-btn-soft text-xs"
            style={autoPoll ? { color: 'var(--good)' } : undefined}
          >
            {autoPoll ? <Play className="h-3 w-3" /> : <PauseCircle className="h-3 w-3" />}
            {autoPoll ? '自动刷新: 开' : '自动刷新: 关'}
          </button>

          <button
            type="button"
            disabled={loading}
            onClick={() => {
              void loadList()
              if (selectedId) void loadDetail(selectedId)
            }}
            className="neko-btn neko-btn-soft text-xs"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            刷新
          </button>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
        <div className="neko-modes">
          {(
            [
              { key: 'ALL', label: `全部 (${tasks.length})` },
              { key: 'WAITING', label: `待确认${waitingCount > 0 ? ` (${waitingCount})` : ''}` },
              { key: 'ACTIVE', label: `执行中${activeCount > 0 ? ` (${activeCount})` : ''}` },
              { key: 'COMPLETED', label: '已完成' },
              { key: 'FAILED', label: '失败' },
              { key: 'CANCELLED', label: '已取消' },
            ] as { key: FilterKey; label: string }[]
          ).map((item) => (
            <button
              key={item.key}
              type="button"
              aria-pressed={filter === item.key}
              onClick={() => setFilter(item.key)}
            >
              {item.label}
            </button>
          ))}
        </div>
        {workflows.length > 0 && (
          <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
            已注册工作流模板：{workflows.map((w) => w.workflow_id).join(' · ')}
          </span>
        )}
      </div>

      {/* Main Master-Detail Layout */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3.5 md:grid-cols-12">
        {/* Left Task List */}
        <div className="neko-card flex min-h-0 flex-col gap-2 overflow-hidden p-3 md:col-span-5">
          <div className="flex shrink-0 items-center justify-between px-1">
            <span className="text-xs font-extrabold" style={{ color: 'var(--muted)' }}>
              任务队列 ({filteredTasks.length})
            </span>
          </div>

          {filteredTasks.length === 0 ? (
            <div
              className="neko-subbox flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-xs"
              style={{ color: 'var(--muted)' }}
            >
              <ListChecks className="h-7 w-7 opacity-40" />
              <div className="font-bold">暂无自动化任务记录</div>
              <p className="m-0 max-w-xs leading-relaxed opacity-80">
                当 AI 通过 MCP 调用 <code className="mono">agent_create_task</code> 或{' '}
                <code className="mono">agent_run_workflow</code> 时，任务会实时出现在这里。
              </p>
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto pr-0.5">
              {filteredTasks.map((t) => {
                const st = statusStyle(t.status)
                const isSelected = t.task_id === selectedId
                const isWaiting = t.status === 'WAITING'
                const pct = Math.round((t.progress || 0) * 100)
                return (
                  <button
                    key={t.task_id}
                    type="button"
                    onClick={() => setSelectedId(t.task_id)}
                    className="w-full rounded-xl p-3 text-left transition"
                    style={{
                      background: isSelected ? 'var(--accent-soft)' : 'var(--surface-soft)',
                      border: isWaiting
                        ? '1px solid rgba(217,119,6,0.55)'
                        : isSelected
                          ? '1px solid var(--accent)'
                          : '1px solid var(--line)',
                      cursor: 'pointer',
                    }}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-xs font-extrabold">{t.name}</div>
                        <div className="mono mt-0.5 text-[10.5px]" style={{ color: 'var(--muted)' }}>
                          {t.task_id} · {t.task_type}
                        </div>
                      </div>
                      <span
                        className="shrink-0 rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                        style={{ background: st.bg, color: st.fg }}
                      >
                        {st.label}
                      </span>
                    </div>

                    <div className="mt-2 flex items-center gap-2">
                      <div
                        className="h-1.5 flex-1 overflow-hidden rounded-full"
                        style={{ background: 'var(--line)' }}
                      >
                        <div
                          className="h-full rounded-full transition-all"
                          style={{
                            width: `${pct}%`,
                            background:
                              t.status === 'FAILED'
                                ? 'var(--bad)'
                                : t.status === 'WAITING'
                                  ? 'var(--warn)'
                                  : t.status === 'COMPLETED'
                                    ? 'var(--good)'
                                    : 'var(--accent)',
                          }}
                        />
                      </div>
                      <span className="mono text-[10.5px] font-bold" style={{ color: 'var(--muted)' }}>
                        {pct}%
                      </span>
                    </div>

                    <div
                      className="mt-1.5 flex items-center justify-between gap-2 text-[11px]"
                      style={{ color: 'var(--muted)' }}
                    >
                      <span className="truncate">{t.message || '--'}</span>
                      <span className="mono shrink-0">{formatIsoShort(t.updated_at)}</span>
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </div>

        {/* Right Task Detail */}
        <div className="neko-card flex min-h-0 flex-col gap-3 overflow-hidden p-4 md:col-span-7">
          {!detail ? (
            <div
              className="neko-subbox flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center text-xs"
              style={{ color: 'var(--muted)' }}
            >
              <ShieldCheck className="h-7 w-7 opacity-40" />
              <span>选择左侧任务以查看步骤时间线、验证结果与审计日志</span>
            </div>
          ) : (
            <>
              {/* Detail Header */}
              <div className="flex shrink-0 flex-wrap items-start justify-between gap-3 border-b pb-3" style={{ borderColor: 'var(--line)' }}>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="m-0 text-sm font-extrabold">{detail.name}</h2>
                    <span
                      className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                      style={{
                        background: statusStyle(detail.status).bg,
                        color: statusStyle(detail.status).fg,
                      }}
                    >
                      {statusStyle(detail.status).label}
                    </span>
                  </div>
                  <div className="mono mt-1 text-[11px]" style={{ color: 'var(--muted)' }}>
                    {detail.task_id} · 创建于 {formatIsoShort(detail.created_at)} · 更新于{' '}
                    {formatIsoShort(detail.updated_at)}
                    {Boolean(detail.metadata?.agent_mode) && (
                      <> · Plan v{String(detail.metadata?.plan_version ?? 1)}</>
                    )}
                  </div>
                  {Boolean(detail.metadata?.goal) && (
                    <p className="m-0 mt-1 text-xs font-semibold" style={{ color: 'var(--ink)' }}>
                      目标：{String(detail.metadata?.goal)}
                    </p>
                  )}
                  {detail.message && (
                    <p className="m-0 mt-1 text-xs" style={{ color: 'var(--muted)' }}>
                      {detail.message}
                    </p>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {(detail.status === 'FAILED' ||
                    detail.status === 'CANCELLED' ||
                    detail.status === 'CREATED') && (
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() => handleResume(detail.task_id, false)}
                      className="neko-btn neko-btn-primary text-xs"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      从断点恢复
                    </button>
                  )}
                  {(ACTIVE_STATUSES.has(detail.status) || detail.status === 'WAITING') && (
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() => handleCancel(detail.task_id)}
                      className="neko-btn neko-btn-danger text-xs"
                    >
                      <Square className="h-3 w-3" />
                      取消任务
                    </button>
                  )}
                </div>
              </div>

              {/* Irreversible Confirmation Banner */}
              {detail.status === 'WAITING' && pendingIrreversibleStep && (
                <div
                  className="flex shrink-0 flex-wrap items-center justify-between gap-3 rounded-xl p-3.5"
                  style={{
                    background: 'var(--warn-soft)',
                    border: '1px solid rgba(217,119,6,0.45)',
                  }}
                >
                  <div className="min-w-0 flex-1">
                    <div
                      className="flex items-center gap-1.5 text-xs font-extrabold"
                      style={{ color: 'var(--warn)' }}
                    >
                      <AlertTriangle className="h-4 w-4 shrink-0" />
                      不可逆步骤待人工确认：{pendingIrreversibleStep.name || pendingIrreversibleStep.action}
                    </div>
                    <p className="m-0 mt-1 text-[11.5px] leading-relaxed" style={{ color: 'var(--ink)' }}>
                      {pendingIrreversibleStep.confirmation_reason ||
                        '该步骤已标记为不可逆操作（如发送消息、删除或外部提交）或存在目标歧义。为防止误操作，系统已暂停，请确认当前界面状态后再决定放行或取消。'}
                    </p>
                    {pendingIrreversibleStep.error &&
                      pendingIrreversibleStep.error !== pendingIrreversibleStep.confirmation_reason && (
                        <div className="mono mt-1 text-[11px]" style={{ color: 'var(--bad)' }}>
                          原因详情: {pendingIrreversibleStep.error}
                        </div>
                      )}
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() =>
                        detail.metadata?.agent_mode
                          ? handleConfirmAction(detail.task_id, pendingIrreversibleStep.step_id, false)
                          : handleCancel(detail.task_id)
                      }
                      className="neko-btn neko-btn-soft text-xs"
                      style={{ color: 'var(--bad)' }}
                    >
                      拒绝并取消
                    </button>
                    <button
                      type="button"
                      disabled={actionBusy}
                      onClick={() =>
                        detail.metadata?.agent_mode
                          ? handleConfirmAction(detail.task_id, pendingIrreversibleStep.step_id, true)
                          : handleResume(detail.task_id, true)
                      }
                      className="neko-btn neko-btn-primary text-xs"
                    >
                      <ShieldCheck className="h-3.5 w-3.5" />
                      {actionBusy ? '处理中...' : '确认并继续执行'}
                    </button>
                  </div>
                </div>
              )}

              {/* Steps Timeline */}
              <div
                className={
                  showEvents
                    ? 'flex min-h-0 max-h-[55%] shrink-0 flex-col gap-2'
                    : 'flex min-h-0 flex-1 flex-col gap-2'
                }
              >
                <div className="shrink-0 text-xs font-extrabold" style={{ color: 'var(--muted)' }}>
                  步骤执行时间线 ({detail.steps?.length ?? 0})
                </div>
                <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto pr-0.5">
                  {(detail.steps ?? []).map((step, idx) => {
                    const st = statusStyle(step.status)
                    const vBadge = verificationBadgeStyle(step.verification?.status)
                    const rBadge = riskBadgeStyle(step.risk_level)
                    return (
                      <div
                        key={step.step_id || idx}
                        className="neko-subbox flex flex-col gap-1.5 p-3 text-xs"
                        style={
                          step.status === 'NEEDS_CONFIRMATION'
                            ? { borderColor: 'rgba(217,119,6,0.5)' }
                            : undefined
                        }
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                            <StepIcon status={step.status} />
                            <span className="font-extrabold">
                              #{idx + 1} {step.name || step.action}
                            </span>
                            <code
                              className="mono rounded px-1.5 py-0.5 text-[10.5px]"
                              style={{ background: 'var(--surface-strong)', color: 'var(--muted)' }}
                            >
                              {step.action}
                            </code>
                            {rBadge && (
                              <span
                                className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                                style={{ background: rBadge.bg, color: rBadge.fg }}
                              >
                                {rBadge.label}
                              </span>
                            )}
                            {step.irreversible && (
                              <span
                                className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                                style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                              >
                                不可逆
                              </span>
                            )}
                            {vBadge && (
                              <span
                                className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                                style={{ background: vBadge.bg, color: vBadge.fg }}
                              >
                                {vBadge.label}
                              </span>
                            )}
                            {step.idempotency_key && (
                              <span
                                className="mono inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px]"
                                style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                              >
                                <KeyRound className="h-2.5 w-2.5" />
                                {step.idempotency_key}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2">
                            {step.attempts > 0 && (
                              <span className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
                                尝试 {step.attempts}次
                              </span>
                            )}
                            <span
                              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                              style={{ background: st.bg, color: st.fg }}
                            >
                              {st.label}
                            </span>
                          </div>
                        </div>

                        {step.verification?.summary && (
                          <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                            核验依据：{step.verification.summary}
                          </div>
                        )}

                        {step.error && (
                          <div
                            className="mono rounded-lg px-2.5 py-1.5 text-[11px] break-all"
                            style={{ background: 'var(--bad-soft)', color: 'var(--bad)' }}
                          >
                            {step.error}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>

              {/* Event Log */}
              <div
                className={
                  showEvents
                    ? 'flex min-h-[120px] flex-1 flex-col gap-1.5 border-t pt-2.5'
                    : 'flex shrink-0 flex-col gap-1.5 border-t pt-2.5'
                }
                style={{ borderColor: 'var(--line)' }}
              >
                <button
                  type="button"
                  onClick={() => setShowEvents((v) => !v)}
                  className="flex shrink-0 items-center justify-between text-xs font-extrabold"
                  style={{ background: 'transparent', border: 'none', color: 'var(--muted)', cursor: 'pointer', padding: 0 }}
                >
                  <span className="inline-flex items-center gap-1.5">
                    <Terminal className="h-3.5 w-3.5" />
                    步骤审计事件 ({detail.events?.length ?? 0})
                  </span>
                  <span className="text-[11px]">{showEvents ? '收起' : '展开'}</span>
                </button>

                {showEvents && (
                  <div className="neko-subbox flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto p-2.5 text-[11px]">
                    {(detail.events ?? []).length === 0 ? (
                      <span style={{ color: 'var(--muted)' }}>暂无事件记录</span>
                    ) : (
                      (detail.events ?? []).map((ev) => (
                        <div key={ev.id} className="flex items-start gap-2 leading-snug">
                          <span className="mono shrink-0" style={{ color: 'var(--muted)' }}>
                            {formatIsoShort(ev.timestamp)}
                          </span>
                          <span
                            className="mono shrink-0 rounded px-1 font-bold"
                            style={{
                              background:
                                ev.level === 'ERROR'
                                  ? 'var(--bad-soft)'
                                  : ev.level === 'WARNING'
                                    ? 'var(--warn-soft)'
                                    : 'var(--surface-strong)',
                              color:
                                ev.level === 'ERROR'
                                  ? 'var(--bad)'
                                  : ev.level === 'WARNING'
                                    ? 'var(--warn)'
                                    : 'var(--accent)',
                            }}
                          >
                            {ev.event_type}
                          </span>
                          <span className="min-w-0 flex-1 break-words">{ev.message}</span>
                        </div>
                      ))
                    )}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
