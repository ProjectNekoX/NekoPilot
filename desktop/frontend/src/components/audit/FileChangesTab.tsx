import { useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'
import { CheckCheck, CheckCircle2, FileDiff, History, Loader2, RotateCcw, ShieldCheck } from 'lucide-react'
import type { FileChangeDiff, FileChangeRecord } from '../../types'
import { backend } from '../../wailsBridge'
import DiffViewer from '../DiffViewer'
import type { ConfirmModalState } from '../ConfirmModal'
import {
  actionBadge,
  DiffSkeleton,
  formatLocalDateTime,
  formatLocalTime,
  PanelLoadingOverlay,
  type ChangeFilter,
} from './auditHelpers'

interface Props {
  changes: FileChangeRecord[]
  loadingChanges: boolean
  pendingReviewCount: number
  onSetChanges: (updater: (prev: FileChangeRecord[]) => FileChangeRecord[]) => void
  onReloadChanges: (opts?: { silent?: boolean }) => Promise<void>
  onRequestConfirm: (state: ConfirmModalState) => void
  onReload: () => void
  onNotify: (type: 'ok' | 'err', text: string) => void
  refreshDiffRef: MutableRefObject<(() => Promise<void>) | null>
}

export default function FileChangesTab({
  changes,
  loadingChanges,
  pendingReviewCount,
  onSetChanges,
  onReloadChanges,
  onRequestConfirm,
  onReload,
  onNotify,
  refreshDiffRef,
}: Props) {
  const [changeFilter, setChangeFilter] = useState<ChangeFilter>('all')
  const [selectedChangeId, setSelectedChangeId] = useState<string | null>(() => changes[0]?.id ?? null)
  const [selectedDiff, setSelectedDiff] = useState<FileChangeDiff | null>(null)
  const [loadingDiff, setLoadingDiff] = useState(false)
  const [rollingBackId, setRollingBackId] = useState<string | null>(null)
  const [reviewingId, setReviewingId] = useState<string | null>(null)
  const [reviewingAll, setReviewingAll] = useState(false)
  const changeDiffCacheRef = useRef<Map<string, FileChangeDiff>>(new Map())

  const filteredChanges = useMemo(() => {
    switch (changeFilter) {
      case 'pending': return changes.filter((c) => !c.rolled_back && !c.reviewed)
      case 'reviewed': return changes.filter((c) => Boolean(c.reviewed) && !c.rolled_back)
      case 'rolled_back': return changes.filter((c) => c.rolled_back)
      default: return changes
    }
  }, [changes, changeFilter])

  const activeChangeMeta = useMemo(
    () => changes.find((c) => c.id === selectedChangeId) ?? null,
    [changes, selectedChangeId],
  )

  const fetchChangeDiff = async (changeId: string, force = false) => {
    if (!backend.isAvailable() || !changeId) return
    const cached = changeDiffCacheRef.current.get(changeId)
    if (cached && !force) {
      setSelectedDiff(cached)
      setLoadingDiff(false)
      return
    }
    setLoadingDiff(true)
    const startedAt = performance.now()
    try {
      const diff = await backend.getFileChangeDiff(changeId)
      changeDiffCacheRef.current.set(changeId, diff)
      if (force) {
        const elapsed = performance.now() - startedAt
        if (elapsed < 220) await new Promise((r) => window.setTimeout(r, 220 - elapsed))
      }
      setSelectedDiff(diff)
    } catch {
      if (!cached) setSelectedDiff(null)
    } finally {
      setLoadingDiff(false)
    }
  }

  useEffect(() => {
    for (const rec of changes) {
      const cached = changeDiffCacheRef.current.get(rec.id)
      if (cached) changeDiffCacheRef.current.set(rec.id, { ...cached, ...rec })
    }
    if (changes.length === 0) {
      setSelectedChangeId(null)
      setSelectedDiff(null)
    }
  }, [changes])

  useEffect(() => {
    if (filteredChanges.length === 0) return
    if (!selectedChangeId || !filteredChanges.some((c) => c.id === selectedChangeId)) {
      setSelectedChangeId(filteredChanges[0].id)
    }
  }, [changeFilter, filteredChanges, selectedChangeId])

  useEffect(() => {
    if (!selectedChangeId) return
    void fetchChangeDiff(selectedChangeId, false)
  }, [selectedChangeId])

  useEffect(() => {
    if (!activeChangeMeta) return
    setSelectedDiff((prev) =>
      prev && prev.id === activeChangeMeta.id ? { ...prev, ...activeChangeMeta } : prev,
    )
  }, [activeChangeMeta])

  useEffect(() => {
    refreshDiffRef.current = async () => {
      if (selectedChangeId) await fetchChangeDiff(selectedChangeId, true)
    }
    return () => { refreshDiffRef.current = null }
  }, [selectedChangeId])

  const handleReviewChange = async (rec: FileChangeRecord, nextReviewed: boolean) => {
    setReviewingId(rec.id)
    try {
      const res = await backend.reviewFileChange(rec.id, nextReviewed)
      const updated = res.record
      onSetChanges((prev) => prev.map((c) => (c.id === updated.id ? { ...c, ...updated } : c)))
      const cached = changeDiffCacheRef.current.get(updated.id)
      if (cached) changeDiffCacheRef.current.set(updated.id, { ...cached, ...updated })
      setSelectedDiff((prev) => (prev && prev.id === updated.id ? { ...prev, ...updated } : prev))
      onNotify('ok', res.detail || (nextReviewed ? '已标记检查通过' : '已取消通过状态'))
      if (nextReviewed && changeFilter === 'pending') {
        const nextPending = changes.find((c) => c.id !== rec.id && !c.rolled_back && !c.reviewed)
        if (nextPending) setSelectedChangeId(nextPending.id)
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setReviewingId(null)
    }
  }

  const handleReviewAll = async () => {
    if (pendingReviewCount === 0) return
    setReviewingAll(true)
    try {
      const res = await backend.reviewAllFileChanges()
      onNotify('ok', res.detail || `已全部标记检查通过 (${res.reviewed_count})`)
      await onReloadChanges({ silent: true })
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setReviewingAll(false)
    }
  }

  const handleRollback = (rec: FileChangeRecord) => {
    onRequestConfirm({
      title: '确认回滚该次文件改动？',
      description: '将把文件恢复到本次 AI 修改前的快照状态；若文件之后还有人工修改，可能会被覆盖。',
      detail: rec.path,
      confirmLabel: '确认回滚',
      tone: 'warn',
      onConfirm: async () => {
        setRollingBackId(rec.id)
        try {
          const res = await backend.rollbackFileChange(rec.id)
          const updated = res.record
          onSetChanges((prev) => prev.map((c) => (c.id === updated.id ? { ...c, ...updated } : c)))
          const cached = changeDiffCacheRef.current.get(updated.id)
          if (cached) changeDiffCacheRef.current.set(updated.id, { ...cached, ...updated })
          setSelectedDiff((prev) => (prev && prev.id === updated.id ? { ...prev, ...updated } : prev))
          onNotify('ok', res.detail || `已回滚改动: ${rec.path}`)
          await onReloadChanges({ silent: true })
          onReload()
        } finally {
          setRollingBackId(null)
        }
      },
    })
  }

  const isChangesEmpty = filteredChanges.length === 0

  return (
    <div className="flex flex-1 flex-col gap-3">
      <div className="grid flex-1 grid-cols-1 items-stretch gap-3.5 lg:grid-cols-12">
        {/* Left: Change List */}
        <div className="neko-card relative flex min-h-[460px] flex-col overflow-hidden p-0 lg:col-span-4">
        {loadingChanges && <div className="neko-loading-bar" />}
        <div
          className="space-y-2 px-3.5 py-2.5"
          style={{
            background: 'var(--surface-soft)',
            borderBottom: '1px solid var(--line)',
          }}
        >
          <div className="flex items-center justify-between gap-2 text-[11px] font-bold">
            <span style={{ color: 'var(--muted)' }}>
              待检查 <span style={{ color: pendingReviewCount > 0 ? 'var(--accent)' : 'var(--good)' }}>{pendingReviewCount}</span> / 共 {changes.length}
            </span>
            {pendingReviewCount > 0 && (
              <button
                type="button"
                disabled={reviewingAll}
                onClick={handleReviewAll}
                className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-bold transition hover:opacity-90"
                style={{
                  background: 'var(--good-soft)',
                  color: 'var(--good)',
                  border: '1px solid rgba(14, 165, 122, 0.25)',
                }}
                data-tooltip="将所有未回滚的待检查改动一次性标记为已通过"
              >
                {reviewingAll ? <Loader2 className="h-3 w-3 animate-spin" /> : <CheckCheck className="h-3 w-3" />}
                {reviewingAll ? '处理中...' : '全部通过'}
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1">
            {(
              [
                ['all', '全部'],
                ['pending', '待检查'],
                ['reviewed', '已通过'],
                ['rolled_back', '已回滚'],
              ] as [ChangeFilter, string][]
            ).map(([key, label]) => {
              const active = changeFilter === key
              return (
                <button
                  key={key}
                  type="button"
                  onClick={() => setChangeFilter(key)}
                  className="rounded-full px-2 py-0.5 text-[10.5px] font-semibold transition"
                  style={{
                    background: active ? 'var(--accent-soft)' : 'transparent',
                    color: active ? 'var(--accent)' : 'var(--muted)',
                    border: active ? '1px solid var(--line-strong)' : '1px solid transparent',
                  }}
                >
                  {label}
                </button>
              )
            })}
          </div>
        </div>

        <div
          className={
            isChangesEmpty
              ? 'flex flex-1 flex-col items-center justify-center gap-3 px-5 py-10 text-center'
              : 'min-h-0 flex-1 max-h-[calc(100vh-235px)] overflow-y-auto p-2 space-y-1.5'
          }
        >
          {loadingChanges && changes.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-2.5 text-xs" style={{ color: 'var(--muted)' }}>
              <Loader2 className="h-5 w-5 animate-spin" style={{ color: 'var(--accent)' }} />
              <span>正在加载 AI 文件改动记录...</span>
            </div>
          ) : isChangesEmpty ? (
            <>
              <div
                className="flex h-11 w-11 items-center justify-center rounded-2xl"
                style={{
                  background: 'var(--good-soft)',
                  color: 'var(--good)',
                  border: '1px solid rgba(14, 165, 122, 0.24)',
                }}
              >
                <FileDiff className="h-5 w-5" />
              </div>
              <div className="space-y-1">
                <div className="text-[13.5px] font-bold">
                  {changes.length === 0 ? '暂无文件改动记录' : '当前筛选下暂无记录'}
                </div>
                <div className="text-[11.5px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                  {changes.length === 0
                    ? 'AI 执行 fs_write_file / fs_edit_file / fs_move_file / fs_delete_file 后，将自动记录修改前快照与 Diff。'
                    : '当前筛选状态下没有匹配的文件改动，可切换筛选查看全部历史。'}
                </div>
              </div>
              {changes.length > 0 && changeFilter !== 'all' && (
                <button
                  type="button"
                  onClick={() => setChangeFilter('all')}
                  className="neko-btn neko-btn-soft mt-1 py-1.5 px-3 text-xs"
                >
                  查看全部 ({changes.length})
                </button>
              )}
            </>
          ) : (
            filteredChanges.map((rec) => {
              const badge = actionBadge(rec.action)
              const active = selectedChangeId === rec.id
              const isReviewed = Boolean(rec.reviewed) && !rec.rolled_back
              return (
                <button
                  key={rec.id}
                  type="button"
                  onClick={() => setSelectedChangeId(rec.id)}
                  className="w-full rounded-xl px-3 py-2.5 text-left text-xs transition hover:opacity-95"
                  style={{
                    background: active ? 'var(--accent-soft)' : 'var(--surface-soft)',
                    border: active ? '1px solid var(--line-strong)' : '1px solid var(--line)',
                    opacity: isReviewed || rec.rolled_back ? 0.82 : 1,
                  }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span
                        className="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                        style={{ background: badge.bg, color: badge.color }}
                      >
                        {badge.label}
                      </span>
                      {isReviewed && (
                        <span
                          className="inline-flex shrink-0 items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          <CheckCircle2 className="h-2.5 w-2.5" /> 已通过
                        </span>
                      )}
                      {rec.rolled_back && (
                        <span
                          className="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                        >
                          已回滚
                        </span>
                      )}
                    </div>
                    <span
                      className="mono shrink-0 text-[10.5px]"
                      style={{ color: 'var(--muted)' }}
                      data-tooltip={formatLocalDateTime(rec.timestamp)}
                    >
                      {formatLocalTime(rec.timestamp)}
                    </span>
                  </div>
                  <div
                    className="mono mt-1 truncate font-semibold text-[11.5px]"
                    data-tooltip={rec.path}
                  >
                    {rec.path}
                  </div>
                  <div className="mt-1 flex items-center justify-between gap-2 text-[10.5px]">
                    <span className="truncate" style={{ color: 'var(--muted)' }}>
                      {rec.client_id} · {rec.tool}
                    </span>
                    {(rec.lines_added > 0 || rec.lines_removed > 0) && (
                      <span className="mono shrink-0 font-bold">
                        <span style={{ color: 'var(--good)' }}>+{rec.lines_added}</span>{' '}
                        <span style={{ color: 'var(--bad)' }}>-{rec.lines_removed}</span>
                      </span>
                    )}
                  </div>
                </button>
              )
            })
          )}
        </div>
      </div>

      {/* Right: Diff Viewer + Approve + Rollback (Zero-flicker with smooth loading animation) */}
      <div className="neko-card relative flex min-h-[460px] flex-col gap-3 overflow-hidden lg:col-span-8">
        {loadingDiff && selectedDiff && <PanelLoadingOverlay label="正在刷新改动差异..." />}

        {!selectedDiff && (loadingDiff || (loadingChanges && changes.length === 0)) ? (
          <DiffSkeleton label="正在加载文件改动 Diff..." fillHeight />
        ) : !selectedDiff ? (
          <div className="flex flex-1 flex-col items-center justify-center gap-5 px-4 py-8 text-center">
            <div
              className="flex h-12 w-12 items-center justify-center rounded-2xl"
              style={{
                background: 'var(--accent-soft)',
                color: 'var(--accent)',
                border: '1px solid var(--line-strong)',
              }}
            >
              <ShieldCheck className="h-6 w-6" />
            </div>
            <div className="max-w-md space-y-1">
              <div className="text-[14px] font-bold">
                {changes.length === 0
                  ? '文件改动追踪已就绪，等待 AI 文件操作'
                  : '在左侧选择一条文件改动查看详情'}
              </div>
              <p className="m-0 text-xs leading-relaxed" style={{ color: 'var(--muted)' }}>
                所有通过 MCP 文件工具触发的写入、编辑、移动与删除都会自动留存前后快照，支持逐行审查红删绿增 Diff、标记检查通过或一键回滚。
              </p>
            </div>
            <div className="grid w-full max-w-2xl grid-cols-1 gap-2.5 text-left sm:grid-cols-3">
              <div className="neko-subbox p-3 space-y-1">
                <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                  <History className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                  修改前自动快照
                </div>
                <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                  每次写入或编辑前自动备份原始内容至 <code className="mono">.cache/snapshots</code>，改动过程全程可追溯。
                </div>
              </div>
              <div className="neko-subbox p-3 space-y-1">
                <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                  <FileDiff className="h-3.5 w-3.5" style={{ color: 'var(--accent-2)' }} />
                  红删绿增 Diff 审查
                </div>
                <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                  支持文本代码行级 Diff 与图片前后视觉对比，逐条核对无误后可点击「检查通过」归档。
                </div>
              </div>
              <div className="neko-subbox p-3 space-y-1">
                <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                  <RotateCcw className="h-3.5 w-3.5" style={{ color: 'var(--good)' }} />
                  快照一键回滚
                </div>
                <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                  发现误改随时点击「一键回滚」秒级恢复至 AI 修改前状态，回滚记录同步写入审计流水。
                </div>
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                    style={{
                      background: actionBadge(selectedDiff.action).bg,
                      color: actionBadge(selectedDiff.action).color,
                    }}
                  >
                    {actionBadge(selectedDiff.action).label}
                  </span>
                  <code className="mono text-xs font-bold break-all select-text">
                    {selectedDiff.path}
                  </code>
                  {Boolean(selectedDiff.reviewed) && !selectedDiff.rolled_back && (
                    <span
                      className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                      style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                      data-tooltip={
                        selectedDiff.reviewed_at
                          ? `通过时间: ${formatLocalDateTime(selectedDiff.reviewed_at)}`
                          : undefined
                      }
                    >
                      <CheckCircle2 className="h-3 w-3" /> 已检查通过
                    </span>
                  )}
                  {selectedDiff.rolled_back && (
                    <span
                      className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                      style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                    >
                      已回滚
                    </span>
                  )}
                </div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  {formatLocalDateTime(selectedDiff.timestamp)} · {selectedDiff.client_id} ·{' '}
                  {selectedDiff.summary}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 shrink-0">
                {!selectedDiff.rolled_back && (
                  <button
                    type="button"
                    disabled={reviewingId === selectedDiff.id}
                    onClick={() => handleReviewChange(selectedDiff, !selectedDiff.reviewed)}
                    className={`neko-btn text-xs ${
                      selectedDiff.reviewed ? 'neko-btn-soft' : 'neko-btn-primary'
                    }`}
                    style={
                      selectedDiff.reviewed
                        ? {
                            color: 'var(--good)',
                            borderColor: 'rgba(14, 165, 122, 0.35)',
                          }
                        : undefined
                    }
                    data-tooltip={
                      selectedDiff.reviewed
                        ? '点击可取消已通过标记，重新放回待检查列表'
                        : '确认此文件改动无误并标记为检查通过'
                    }
                  >
                    {reviewingId === selectedDiff.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
                    {reviewingId === selectedDiff.id
                      ? '处理中...'
                      : selectedDiff.reviewed
                        ? '取消通过'
                        : '检查通过'}
                  </button>
                )}

                <button
                  type="button"
                  disabled={!selectedDiff.can_rollback || rollingBackId === selectedDiff.id}
                  onClick={() => handleRollback(selectedDiff)}
                  className="neko-btn neko-btn-soft shrink-0 text-xs"
                  style={{
                    color: selectedDiff.can_rollback ? 'var(--warn)' : 'var(--muted)',
                  }}
                  data-tooltip={
                    selectedDiff.rolled_back
                      ? '该改动已回滚'
                      : selectedDiff.can_rollback
                        ? '将文件恢复至本次 AI 操作前的快照状态'
                        : '该记录无可用回滚快照'
                  }
                >
                  {rollingBackId === selectedDiff.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCcw className="h-3.5 w-3.5" />}
                  {rollingBackId === selectedDiff.id
                    ? '回滚中...'
                    : selectedDiff.rolled_back
                      ? '已回滚'
                      : '一键回滚'}
                </button>
              </div>
            </div>

            <DiffViewer
              lines={selectedDiff.lines}
              images={selectedDiff.images}
              truncated={selectedDiff.truncated}
              note={selectedDiff.note}
              maxHeightClass="max-h-[calc(100vh-285px)]"
              fillHeight
            />
          </>
        )}
        </div>
      </div>
    </div>
  )
}
