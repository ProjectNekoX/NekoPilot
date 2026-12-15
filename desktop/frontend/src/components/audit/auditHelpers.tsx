import { Loader2 } from 'lucide-react'

export type AuditSubTab = 'stream' | 'changes' | 'trash' | 'git'
export type ChangeFilter = 'all' | 'pending' | 'reviewed' | 'rolled_back'

export function formatLocalTime(iso: string): string {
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

export function formatLocalDateTime(iso: string): string {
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

export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let val = bytes
  let idx = 0
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx++
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`
}

export function actionBadge(action: string): { label: string; bg: string; color: string } {
  switch (action) {
    case 'create':
      return { label: '新建', bg: 'var(--good-soft)', color: 'var(--good)' }
    case 'modify':
      return { label: '修改', bg: 'var(--accent-soft)', color: 'var(--accent)' }
    case 'move':
      return { label: '移动', bg: 'var(--warn-soft)', color: 'var(--warn)' }
    case 'delete':
      return { label: '删除', bg: 'var(--bad-soft)', color: 'var(--bad)' }
    default:
      return { label: action, bg: 'var(--surface-soft)', color: 'var(--muted)' }
  }
}

export function gitStatusBadge(status: string): { label: string; bg: string; color: string } {
  switch (status) {
    case 'A':
    case '?':
      return { label: status === '?' ? '未跟踪' : '新增', bg: 'var(--good-soft)', color: 'var(--good)' }
    case 'D':
      return { label: '删除', bg: 'var(--bad-soft)', color: 'var(--bad)' }
    case 'R':
      return { label: '重命名', bg: 'var(--warn-soft)', color: 'var(--warn)' }
    default:
      return { label: '修改', bg: 'var(--accent-soft)', color: 'var(--accent)' }
  }
}

export function DiffSkeleton({
  label = '正在加载差异内容...',
  fillHeight = false,
  variant = 'diff',
}: {
  label?: string
  fillHeight?: boolean
  variant?: 'diff' | 'overview'
}) {
  return (
    <div
      className={`relative overflow-hidden rounded-xl p-4 flex flex-col gap-3.5 ${
        fillHeight ? 'flex-1 min-h-[360px]' : ''
      }`}
      style={{ border: '1px solid var(--line)', background: 'var(--surface-soft)' }}
      aria-busy="true"
    >
      <div className="neko-loading-bar" />
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs font-semibold" style={{ color: 'var(--accent)' }}>
          <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
          <span>{label}</span>
        </div>
        <div className="neko-skeleton-line w-20 rounded-full" style={{ height: '14px' }} />
      </div>

      {variant === 'overview' && (
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
          {[0, 1, 2].map((idx) => (
            <div
              key={idx}
              className="rounded-xl p-3 space-y-2"
              style={{ background: 'var(--surface)', border: '1px solid var(--line)' }}
            >
              <div className="neko-skeleton-line w-16" style={{ height: '10px' }} />
              <div className="neko-skeleton-line w-28" style={{ height: '14px' }} />
            </div>
          ))}
        </div>
      )}

      <div
        className={`rounded-xl p-3.5 space-y-3 ${fillHeight ? 'flex-1 flex flex-col justify-between' : ''}`}
        style={{ background: 'var(--surface)', border: '1px solid var(--line)' }}
      >
        <div className="space-y-2.5">
          <div className="neko-skeleton-line w-2/5" />
          <div className="neko-skeleton-line w-4/5" />
          <div className="neko-skeleton-line w-3/4" />
          <div className="neko-skeleton-line w-11/12" />
          <div className="neko-skeleton-line w-2/3" />
          <div className="neko-skeleton-line w-5/6" />
        </div>
        {fillHeight && (
          <div className="space-y-2.5 pt-2" style={{ borderTop: '1px dashed var(--line)' }}>
            <div className="neko-skeleton-line w-1/3" />
            <div className="neko-skeleton-line w-5/6" />
            <div className="neko-skeleton-line w-3/5" />
            <div className="neko-skeleton-line w-4/5" />
          </div>
        )}
      </div>
    </div>
  )
}

export function PanelLoadingOverlay({ label }: { label: string }) {
  return (
    <>
      <div className="neko-loading-bar" />
      <div className="neko-loading-overlay">
        <div
          className="inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-xs font-semibold shadow-sm"
          style={{
            background: 'var(--surface-strong)',
            border: '1px solid var(--line-strong)',
            color: 'var(--accent)',
          }}
        >
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          <span>{label}</span>
        </div>
      </div>
    </>
  )
}

export function getLocalTodayStr(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}
