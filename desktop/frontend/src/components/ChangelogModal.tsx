import { useEffect, useState } from 'react'
import { Loader2, Calendar, Download, History, RefreshCw, Sparkles, X } from 'lucide-react'
import type { AppChangelog, UpdateState } from '../types'
import { backend } from '../wailsBridge'

interface Props {
  open: boolean
  updateState?: UpdateState | null
  onCheckUpdate?: () => void
  onOpenUpdatePanel?: () => void
  onClose: () => void
}

export default function ChangelogModal({
  open,
  updateState,
  onCheckUpdate,
  onOpenUpdatePanel,
  onClose,
}: Props) {
  const [data, setData] = useState<AppChangelog | null>(null)
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!open || !backend.isAvailable()) return
    setLoading(true)
    backend
      .getAppChangelog(1)
      .then((res) => {
        setData(res)
      })
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [open])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, onClose])

  if (!open) return null

  const releases = data?.releases ?? []

  return (
    <div
      className="fixed z-50 flex items-center justify-center p-4"
      style={{
        top: 0,
        right: 0,
        bottom: 0,
        left: 'var(--rail)',
        margin: 0,
        background: 'rgba(12, 10, 32, 0.56)',
        backdropFilter: 'blur(7px)',
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        className="neko-card flex w-full max-w-[700px] flex-col overflow-hidden p-0"
        style={{
          maxHeight: '82vh',
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
        }}
      >
        {/* Header with top-right close button */}
        <div
          className="flex items-center justify-between gap-3 px-5 py-4"
          style={{ borderBottom: '1px solid var(--line)' }}
        >
          <div className="flex items-center gap-3 min-w-0">
            <div
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <History className="h-4.5 w-4.5" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h3 className="m-0 text-[15.5px] font-extrabold tracking-tight">版本更新日志</h3>
                <span
                  className="mono rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  v{data?.current_version || '0.9.4'}
                </span>
              </div>
              <div className="mt-0.5 text-[11.5px]" style={{ color: 'var(--muted)' }}>
                查看 NekoPilot 各版本特性迭代与安全能力增强
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {updateState?.has_update && onOpenUpdatePanel ? (
              <button
                type="button"
                onClick={() => {
                  onClose()
                  onOpenUpdatePanel()
                }}
                className="neko-btn neko-btn-primary py-1.5 px-2.5 text-[11.5px]"
              >
                <Download className="h-3.5 w-3.5" />
                {updateState.status === 'ready'
                  ? `安装 v${updateState.latest_version}`
                  : `升级 v${updateState.latest_version}`}
              </button>
            ) : onCheckUpdate ? (
              <button
                type="button"
                disabled={updateState?.status === 'checking'}
                onClick={onCheckUpdate}
                className="neko-btn neko-btn-soft py-1.5 px-2.5 text-[11.5px]"
                style={{ color: 'var(--accent)' }}
              >
                <RefreshCw className={`h-3.5 w-3.5 ${updateState?.status === 'checking' ? 'animate-spin' : ''}`} />
                {updateState?.status === 'checking' ? '检查中...' : '检查更新'}
              </button>
            ) : null}
            <button
              type="button"
              onClick={onClose}
              className="neko-btn neko-btn-soft shrink-0 p-1.5"
              aria-label="关闭"
              data-tooltip="关闭 (Esc)"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-3.5">
          {loading && !data ? (
            <div className="neko-subbox relative overflow-hidden p-5 space-y-3" aria-busy="true">
              <div className="neko-loading-bar" />
              <div className="flex items-center gap-2 text-xs font-semibold" style={{ color: 'var(--accent)' }}>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span>正在加载版本更新日志...</span>
              </div>
              <div className="space-y-2.5 pt-1">
                <div className="neko-skeleton-line w-1/3" />
                <div className="neko-skeleton-line w-5/6" />
                <div className="neko-skeleton-line w-2/3" />
                <div className="neko-skeleton-line w-4/5" />
              </div>
            </div>
          ) : (
            releases.map((rel, idx) => {
              const isLatest = idx === 0
              return (
                <section
                  key={rel.version}
                  className="neko-subbox p-4 space-y-3"
                  style={
                    isLatest
                      ? {
                          borderColor: 'var(--line-strong)',
                          background: 'var(--surface)',
                        }
                      : undefined
                  }
                >
                  {/* Release Header: version badge + title on left, date pill fixed on right */}
                  <div
                    className="flex items-start justify-between gap-3 pb-2.5"
                    style={{ borderBottom: '1px dashed var(--line)' }}
                  >
                    <div className="flex items-center gap-2 min-w-0 flex-1">
                      <span
                        className="mono inline-flex shrink-0 items-center gap-1 rounded-lg px-2 py-0.5 text-[11.5px] font-extrabold"
                        style={{
                          background: isLatest
                            ? 'linear-gradient(135deg, var(--accent), var(--accent-2))'
                            : 'var(--accent-soft)',
                          color: isLatest ? '#ffffff' : 'var(--accent)',
                        }}
                      >
                        <Sparkles className="h-3 w-3" />v{rel.version}
                      </span>
                      <span
                        className="text-[13px] font-bold leading-snug"
                        style={{ color: 'var(--ink)' }}
                      >
                        {rel.title}
                      </span>
                    </div>

                    <div className="flex shrink-0 items-center gap-1.5">
                      {isLatest && (
                        <span
                          className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          当前
                        </span>
                      )}
                      <span
                        className="mono inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] tabular-nums"
                        style={{
                          background: 'var(--surface-strong)',
                          border: '1px solid var(--line)',
                          color: 'var(--muted)',
                        }}
                      >
                        <Calendar className="h-2.5 w-2.5 opacity-75" />
                        {rel.date}
                      </span>
                    </div>
                  </div>

                  {/* Release Highlights with crisp sakura dot bullets */}
                  <ul className="m-0 p-0 list-none space-y-2 text-[12px] leading-[1.65]">
                    {rel.highlights.map((item, i) => (
                      <li key={i} className="flex items-start gap-2.5" style={{ color: 'var(--ink)' }}>
                        <span
                          aria-hidden="true"
                          className="mt-[8px] h-1.5 w-1.5 shrink-0 rounded-full"
                          style={{
                            background: isLatest
                              ? 'linear-gradient(135deg, var(--accent), var(--accent-2))'
                              : 'var(--accent)',
                            opacity: isLatest ? 0.95 : 0.65,
                          }}
                        />
                        <span className="min-w-0 flex-1">{item}</span>
                      </li>
                    ))}
                  </ul>
                </section>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
