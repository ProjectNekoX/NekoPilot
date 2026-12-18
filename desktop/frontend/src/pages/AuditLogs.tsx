import { useEffect, useMemo, useRef, useState } from 'react'
import { Activity, FileDiff, GitBranch, RefreshCw, Trash2 } from 'lucide-react'
import type { AppConfig, AuditEvent, FileChangeRecord, TrashItem } from '../types'
import { backend } from '../wailsBridge'
import ConfirmModal, { type ConfirmModalState } from '../components/ConfirmModal'
import type { AuditSubTab } from '../components/audit/auditHelpers'
import AuditStreamTab from '../components/audit/AuditStreamTab'
import FileChangesTab from '../components/audit/FileChangesTab'
import TrashTab from '../components/audit/TrashTab'
import GitChangesTab from '../components/audit/GitChangesTab'

interface Props {
  events: AuditEvent[]
  config: AppConfig | null
  onReload: () => void
  onNotify: (type: 'ok' | 'err', text: string) => void
}

export default function AuditLogs({ events, config, onReload, onNotify }: Props) {
  const [subTab, setSubTab] = useState<AuditSubTab>('stream')
  const [refreshing, setRefreshing] = useState(false)

  const [repoRoot, setRepoRoot] = useState('')
  const [changes, setChanges] = useState<FileChangeRecord[]>([])
  const [loadingChanges, setLoadingChanges] = useState(false)
  const [trashItems, setTrashItems] = useState<TrashItem[]>([])
  const [loadingTrash, setLoadingTrash] = useState(false)
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  const streamRefreshRef = useRef<(() => Promise<void>) | null>(null)
  const changesDiffRefreshRef = useRef<(() => Promise<void>) | null>(null)
  const gitRefreshRef = useRef<(() => Promise<void>) | null>(null)

  const pendingReviewCount = useMemo(
    () => changes.filter((c) => !c.rolled_back && !c.reviewed).length,
    [changes],
  )

  const loadChanges = async (opts?: { silent?: boolean }) => {
    if (!backend.isAvailable()) return
    if (!opts?.silent) setLoadingChanges(true)
    try {
      const list = await backend.getRecentFileChanges(100)
      setChanges(list)
    } catch {} finally {
      if (!opts?.silent) setLoadingChanges(false)
    }
  }

  const loadTrash = async (opts?: { silent?: boolean }) => {
    if (!backend.isAvailable()) return
    if (!opts?.silent) setLoadingTrash(true)
    try {
      const items = await backend.listTrashItems()
      setTrashItems(items)
    } catch {} finally {
      if (!opts?.silent) setLoadingTrash(false)
    }
  }

  useEffect(() => {
    if (!backend.isAvailable()) return
    backend.getRepoRoot().then((root) => setRepoRoot(root)).catch(() => {})
    void loadChanges({ silent: true })
    void loadTrash({ silent: true })
  }, [])

  useEffect(() => {
    if (subTab === 'changes') void loadChanges({ silent: changes.length > 0 })
    else if (subTab === 'trash') void loadTrash({ silent: trashItems.length > 0 })
  }, [subTab])

  const fsEventCount = useMemo(
    () => events.filter((e) => e.module === 'filesystem').length,
    [events],
  )
  const prevFsEventCountRef = useRef<number>(fsEventCount)
  useEffect(() => {
    if (fsEventCount !== prevFsEventCountRef.current) {
      prevFsEventCountRef.current = fsEventCount
      void loadChanges({ silent: true })
      if (subTab === 'trash') void loadTrash({ silent: true })
    }
  }, [fsEventCount, subTab])

  const executeConfirm = async () => {
    if (!confirmState) return
    setConfirmBusy(true)
    try {
      await confirmState.onConfirm()
      setConfirmState(null)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setConfirmBusy(false)
    }
  }

  const handleAfterTrashMutation = async () => {
    await loadTrash({ silent: true })
    await loadChanges({ silent: true })
    onReload()
  }

  const handleRefreshCurrent = async () => {
    if (refreshing) return
    setRefreshing(true)
    try {
      onReload()
      if (subTab === 'changes') {
        await loadChanges()
        if (changesDiffRefreshRef.current) await changesDiffRefreshRef.current()
      } else if (subTab === 'trash') {
        await loadTrash()
      } else if (subTab === 'git') {
        if (gitRefreshRef.current) await gitRefreshRef.current()
      } else if (streamRefreshRef.current) {
        await streamRefreshRef.current()
      }
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <div className="flex h-full min-h-[520px] flex-col gap-3.5 pb-2">
      {/* Header + Sub-tabs */}
      <div id="tour-audit-tabs" className="flex shrink-0 flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">实时审计与改动追踪</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            实时监控工具调用、审查 AI 文件改动 Diff、检查通过/一键回滚、还原回收站及查看工作区 Git 变更
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="neko-modes">
            <button type="button" aria-pressed={subTab === 'stream'} onClick={() => setSubTab('stream')}>
              <Activity className="mr-1 inline h-3 w-3" /> 审计流水
            </button>
            <button
              type="button"
              aria-pressed={subTab === 'changes'}
              onClick={() => setSubTab('changes')}
              data-tooltip={
                pendingReviewCount > 0
                  ? `${pendingReviewCount} 条文件改动待检查（共 ${changes.length} 条）`
                  : `全部 ${changes.length} 条文件改动均已处理`
              }
            >
              <FileDiff className="mr-1 inline h-3 w-3" /> 文件改动
              {pendingReviewCount > 0 ? ` (${pendingReviewCount})` : ''}
            </button>
            <button type="button" aria-pressed={subTab === 'trash'} onClick={() => setSubTab('trash')}>
              <Trash2 className="mr-1 inline h-3 w-3" /> 回收站
              {trashItems.length > 0 ? ` (${trashItems.length})` : ''}
            </button>
            <button type="button" aria-pressed={subTab === 'git'} onClick={() => setSubTab('git')}>
              <GitBranch className="mr-1 inline h-3 w-3" /> Git 改动
            </button>
          </div>
          <button
            type="button"
            disabled={refreshing}
            onClick={handleRefreshCurrent}
            className="neko-btn neko-btn-soft"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />{' '}
            {refreshing ? '刷新中' : '刷新'}
          </button>
        </div>
      </div>

      {subTab === 'stream' && (
        <AuditStreamTab events={events} onNotify={onNotify} refreshRef={streamRefreshRef} />
      )}
      {subTab === 'changes' && (
        <FileChangesTab
          changes={changes}
          loadingChanges={loadingChanges}
          pendingReviewCount={pendingReviewCount}
          onSetChanges={setChanges}
          onReloadChanges={loadChanges}
          onRequestConfirm={setConfirmState}
          onReload={onReload}
          onNotify={onNotify}
          refreshDiffRef={changesDiffRefreshRef}
        />
      )}
      {subTab === 'trash' && (
        <TrashTab
          config={config}
          trashItems={trashItems}
          loadingTrash={loadingTrash}
          onAfterTrashMutation={handleAfterTrashMutation}
          onRequestConfirm={setConfirmState}
          onNotify={onNotify}
        />
      )}
      {subTab === 'git' && (
        <GitChangesTab
          config={config}
          repoRoot={repoRoot}
          onNotify={onNotify}
          refreshRef={gitRefreshRef}
        />
      )}

      <ConfirmModal
        state={confirmState}
        busy={confirmBusy}
        onCancel={() => setConfirmState(null)}
        onConfirm={executeConfirm}
      />
    </div>
  )
}
