import { useMemo, useState } from 'react'
import { FileText, Folder, HardDrive, Loader2, RotateCcw, Search, ShieldCheck, Sparkles, Trash2 } from 'lucide-react'
import type { AppConfig, TrashItem } from '../../types'
import { backend } from '../../wailsBridge'
import type { ConfirmModalState } from '../ConfirmModal'
import { formatBytes, formatLocalDateTime } from './auditHelpers'

interface Props {
  config: AppConfig | null
  trashItems: TrashItem[]
  loadingTrash: boolean
  onAfterTrashMutation: () => Promise<void>
  onRequestConfirm: (state: ConfirmModalState) => void
  onNotify: (type: 'ok' | 'err', text: string) => void
}

export default function TrashTab({
  config,
  trashItems,
  loadingTrash,
  onAfterTrashMutation,
  onRequestConfirm,
  onNotify,
}: Props) {
  const [trashSourceFilter, setTrashSourceFilter] = useState<'all' | 'workspace' | 'cache'>('all')
  const [trashQuery, setTrashQuery] = useState('')
  const [restoringPath, setRestoringPath] = useState<string | null>(null)
  const [deletingTrashPath, setDeletingTrashPath] = useState<string | null>(null)
  const [emptyingTrash, setEmptyingTrash] = useState(false)

  const trashStats = useMemo(() => {
    let totalBytes = 0, workspaceCount = 0, cacheCount = 0, dirCount = 0
    for (const item of trashItems) {
      totalBytes += item.size_bytes || 0
      if (item.source === 'cache_trash') cacheCount++
      else workspaceCount++
      if (item.is_dir) dirCount++
    }
    return { totalBytes, workspaceCount, cacheCount, dirCount }
  }, [trashItems])

  const filteredTrashItems = useMemo(() => {
    const q = trashQuery.trim().toLowerCase()
    return trashItems.filter((item) => {
      if (trashSourceFilter === 'workspace' && item.source === 'cache_trash') return false
      if (trashSourceFilter === 'cache' && item.source !== 'cache_trash') return false
      if (!q) return true
      return (
        (item.original_path || '').toLowerCase().includes(q) ||
        item.name.toLowerCase().includes(q) ||
        item.source.toLowerCase().includes(q)
      )
    })
  }, [trashItems, trashSourceFilter, trashQuery])

  const handleRestoreTrash = (item: TrashItem) => {
    onRequestConfirm({
      title: '确认从回收站还原文件？',
      description: '将把软删除的文件移回原始位置；若原路径已存在同名文件，可能会覆盖现有内容。',
      detail: item.original_path || item.trash_path,
      confirmLabel: '确认还原',
      tone: 'warn',
      onConfirm: async () => {
        setRestoringPath(item.trash_path)
        try {
          const res = await backend.restoreTrashItem(item.trash_path)
          onNotify('ok', `已还原文件至 ${res.original_path}`)
          await onAfterTrashMutation()
        } finally {
          setRestoringPath(null)
        }
      },
    })
  }

  const handleDeleteTrashItem = (item: TrashItem) => {
    onRequestConfirm({
      title: '确认彻底删除该回收站条目？',
      description: '将从本地回收站永久移除该条目及其还原元数据，删除后无法再通过回收站恢复。',
      detail: `${item.original_path || item.name} (${item.is_dir ? `文件夹 · ${formatBytes(item.size_bytes)}` : formatBytes(item.size_bytes)})`,
      confirmLabel: '彻底删除',
      tone: 'danger',
      onConfirm: async () => {
        setDeletingTrashPath(item.trash_path)
        try {
          const res = await backend.deleteTrashItem(item.trash_path)
          onNotify('ok', `已彻底删除回收站条目（释放 ${formatBytes(res.freed_bytes)}）`)
          await onAfterTrashMutation()
        } finally {
          setDeletingTrashPath(null)
        }
      },
    })
  }

  const handleEmptyTrash = () => {
    if (trashItems.length === 0 || emptyingTrash) return
    onRequestConfirm({
      title: '确认清空全部回收站？',
      description: '将永久删除工作区 .mcp_trash 与 .cache/trash 中的所有软删除文件、文件夹及还原元数据，此操作不可撤销。',
      detail: `共 ${trashItems.length} 项（工作区 ${trashStats.workspaceCount} 项 · 外部 ${trashStats.cacheCount} 项 · 占用 ${formatBytes(trashStats.totalBytes)}）`,
      confirmLabel: '确认清空',
      tone: 'danger',
      onConfirm: async () => {
        setEmptyingTrash(true)
        try {
          const res = await backend.emptyTrash()
          const skipHint = res.skipped_items > 0 ? `，跳过 ${res.skipped_items} 项占用中文件` : ''
          onNotify('ok', `已清空回收站：移除 ${res.removed_items} 项，释放 ${formatBytes(res.freed_bytes)}${skipHint}`)
          await onAfterTrashMutation()
        } finally {
          setEmptyingTrash(false)
        }
      },
    })
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/* Top Filter, Storage Stats & Empty Trash Toolbar */}
      <div className="neko-card flex shrink-0 flex-wrap items-center justify-between gap-2.5 py-2.5 px-3.5 text-xs">
        <div className="flex flex-1 flex-wrap items-center gap-2 min-w-[220px]">
          <div className="relative flex-1 min-w-[180px] max-w-[340px]">
            <Search
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5"
              style={{ color: 'var(--muted)' }}
            />
            <input
              value={trashQuery}
              onChange={(e) => setTrashQuery(e.target.value)}
              placeholder="搜索原路径、文件名或来源..."
              className="neko-input neko-input-with-icon w-full"
            />
          </div>

          <div className="neko-modes shrink-0">
            {(
              [
                ['all', `全部 (${trashItems.length})`],
                ['workspace', `工作区 (${trashStats.workspaceCount})`],
                ['cache', `外部 (${trashStats.cacheCount})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                aria-pressed={trashSourceFilter === key}
                onClick={() => setTrashSourceFilter(key)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <span
            className="mono inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold"
            style={{
              background: 'var(--surface-soft)',
              border: '1px solid var(--line)',
              color: 'var(--muted)',
            }}
            data-tooltip="工作区 .mcp_trash 与 .cache/trash 合计占用空间"
          >
            <HardDrive className="h-3 w-3" style={{ color: 'var(--accent)' }} />
            占用 {formatBytes(trashStats.totalBytes)}
          </span>

          <button
            type="button"
            disabled={trashItems.length === 0 || emptyingTrash}
            onClick={handleEmptyTrash}
            className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
            style={
              trashItems.length > 0
                ? {
                    color: 'var(--bad)',
                    borderColor: 'rgba(220, 53, 69, 0.32)',
                    background: 'var(--bad-soft)',
                  }
                : undefined
            }
            data-tooltip={
              trashItems.length === 0
                ? '当前回收站为空'
                : '永久删除所有受控回收站中的文件与还原元数据'
            }
          >
            {emptyingTrash ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
            {emptyingTrash ? '清空中...' : '清空回收站'}
          </button>
        </div>
      </div>

      {/* Full-Height Trash Items Card */}
      <div className="neko-card relative flex min-h-0 flex-1 flex-col overflow-hidden p-0">
        {loadingTrash && <div className="neko-loading-bar" />}
        <div
          className="flex shrink-0 flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-[11px] font-bold"
          style={{
            background: 'var(--surface-soft)',
            borderBottom: '1px solid var(--line)',
            color: 'var(--muted)',
          }}
        >
          <span>受控回收站条目（工作区 .mcp_trash 与 .cache/trash）</span>
          <span>
            {loadingTrash
              ? '扫描中...'
              : filteredTrashItems.length === trashItems.length
                ? `共 ${trashItems.length} 项 · ${formatBytes(trashStats.totalBytes)}`
                : `显示 ${filteredTrashItems.length} / ${trashItems.length} 项`}
          </span>
        </div>

        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-3">
          {loadingTrash && trashItems.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-2.5 py-12 text-xs" style={{ color: 'var(--muted)' }}>
              <Loader2 className="h-5 w-5 animate-spin" style={{ color: 'var(--accent)' }} />
              <span>正在扫描受控回收站...</span>
            </div>
          ) : trashItems.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-5 px-4 py-8 text-center">
              <div
                className="flex h-12 w-12 items-center justify-center rounded-2xl"
                style={{
                  background: 'var(--good-soft)',
                  color: 'var(--good)',
                  border: '1px solid rgba(14, 165, 122, 0.24)',
                }}
              >
                <ShieldCheck className="h-6 w-6" />
              </div>
              <div className="max-w-md space-y-1">
                <div className="text-[14px] font-bold">回收站干净整洁，暂无待处理条目</div>
                <p className="m-0 text-xs leading-relaxed" style={{ color: 'var(--muted)' }}>
                  AI 通过 <code className="mono font-semibold">fs_delete_file</code> 删除的文件与文件夹默认会先移入受控回收站，确认无误后再清理，避免误删丢失。
                </p>
              </div>
              <div className="grid w-full max-w-2xl grid-cols-1 gap-2.5 text-left sm:grid-cols-3">
                <div className="neko-subbox p-3 space-y-1">
                  <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                    <Folder className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                    工作区回收站
                  </div>
                  <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    工作区内的删除条目暂存在 <code className="mono">.mcp_trash</code>，随时可还原至原目录。
                  </div>
                </div>
                <div className="neko-subbox p-3 space-y-1">
                  <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                    <HardDrive className="h-3.5 w-3.5" style={{ color: 'var(--accent-2)' }} />
                    外部统一回收站
                  </div>
                  <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    Turbo 外部路径删除统一收纳至 <code className="mono">.cache/trash</code> 并附带原路径元数据。
                  </div>
                </div>
                <div className="neko-subbox p-3 space-y-1">
                  <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                    <RotateCcw className="h-3.5 w-3.5" style={{ color: 'var(--good)' }} />
                    可还原可清空
                  </div>
                  <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    支持单条一键还原、单项彻底删除或一键清空全部，所有操作均记入审计流水。
                  </div>
                </div>
              </div>
            </div>
          ) : filteredTrashItems.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-2.5 py-12 text-center text-xs">
              <span style={{ color: 'var(--muted)' }}>当前筛选条件下没有匹配的回收站条目</span>
              <button
                type="button"
                onClick={() => {
                  setTrashQuery('')
                  setTrashSourceFilter('all')
                }}
                className="neko-btn neko-btn-soft py-1 px-3 text-xs"
              >
                重置筛选
              </button>
            </div>
          ) : (
            <div className="space-y-2">
              {filteredTrashItems.map((item) => {
                const isRestoring = restoringPath === item.trash_path
                const isDeleting = deletingTrashPath === item.trash_path
                const rowBusy = isRestoring || isDeleting || emptyingTrash
                return (
                  <div
                    key={item.trash_path}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-xl px-3.5 py-3 text-xs transition"
                    style={{
                      background: 'var(--surface-soft)',
                      border: '1px solid var(--line)',
                    }}
                  >
                    <div className="flex min-w-0 flex-1 items-start gap-2.5">
                      <div
                        className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
                        style={{
                          background: item.is_dir ? 'var(--warn-soft)' : 'var(--accent-soft)',
                          color: item.is_dir ? 'var(--warn)' : 'var(--accent)',
                        }}
                      >
                        {item.is_dir ? (
                          <Folder className="h-4 w-4" />
                        ) : (
                          <FileText className="h-4 w-4" />
                        )}
                      </div>
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span
                            className="rounded-full px-2 py-0.5 text-[10px] font-bold shrink-0"
                            style={{
                              background:
                                item.source === 'cache_trash'
                                  ? 'var(--warn-soft)'
                                  : 'var(--accent-soft)',
                              color:
                                item.source === 'cache_trash'
                                  ? 'var(--warn)'
                                  : 'var(--accent)',
                            }}
                          >
                            {item.source === 'cache_trash' ? '外部回收站' : item.source}
                          </span>
                          <span
                            className="mono font-bold truncate select-text"
                            data-tooltip={item.original_path || item.name}
                          >
                            {item.original_path || item.name}
                          </span>
                        </div>
                        <div
                          className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px]"
                          style={{ color: 'var(--muted)' }}
                        >
                          <span>删除时间: {formatLocalDateTime(item.deleted_at)}</span>
                          <span>
                            类型/大小:{' '}
                            {item.is_dir
                              ? `文件夹 (${formatBytes(item.size_bytes)})`
                              : formatBytes(item.size_bytes)}
                          </span>
                          <span
                            className="mono truncate max-w-[340px]"
                            data-tooltip={item.trash_path}
                          >
                            暂存: {item.name}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        disabled={!item.can_restore || rowBusy}
                        onClick={() => handleRestoreTrash(item)}
                        className="neko-btn neko-btn-primary py-1.5 px-3 text-xs"
                      >
                        <RotateCcw className="h-3.5 w-3.5" />
                        {isRestoring ? '还原中...' : '一键还原'}
                      </button>
                      <button
                        type="button"
                        disabled={rowBusy}
                        onClick={() => handleDeleteTrashItem(item)}
                        className="neko-btn neko-btn-soft py-1.5 px-2.5 text-xs"
                        style={{ color: 'var(--bad)' }}
                        data-tooltip="从回收站永久删除该条目"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        {isDeleting ? '删除中...' : '彻底删除'}
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>

        {/* Grounded Protection & Storage Footer */}
        <div
          className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-[11px]"
          style={{
            background: 'var(--surface-soft)',
            borderTop: '1px solid var(--line)',
            color: 'var(--muted)',
          }}
        >
          <div className="flex flex-wrap items-center gap-2">
            <span
              className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
              style={{
                background:
                  config?.modules?.filesystem?.soft_delete !== false
                    ? 'var(--good-soft)'
                    : 'var(--warn-soft)',
                color:
                  config?.modules?.filesystem?.soft_delete !== false
                    ? 'var(--good)'
                    : 'var(--warn)',
              }}
            >
              <ShieldCheck className="h-3 w-3" />
              {config?.modules?.filesystem?.soft_delete !== false
                ? '软删除保护已开启'
                : '软删除保护已关闭'}
            </span>
            <span>
              工作区 {trashStats.workspaceCount} 项 · 外部 {trashStats.cacheCount} 项
              {trashStats.dirCount > 0 ? ` · 含 ${trashStats.dirCount} 个文件夹` : ''}
            </span>
          </div>
          <span>还原或清空操作均会自动写入本地审计流水</span>
        </div>
      </div>
    </div>
  )
}
