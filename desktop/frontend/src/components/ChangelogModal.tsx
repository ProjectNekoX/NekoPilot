import { useEffect, useState } from 'react'
import { History, Sparkles, X } from 'lucide-react'
import type { AppChangelog } from '../types'
import { backend } from '../wailsBridge'

interface Props {
  open: boolean
  onClose: () => void
}

export default function ChangelogModal({ open, onClose }: Props) {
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

  if (!open) return null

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
        className="neko-card flex w-full max-w-2xl flex-col overflow-hidden p-0"
        style={{
          maxHeight: '82vh',
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
        }}
      >
        {/* Header with top-right close button */}
        <div
          className="flex items-start justify-between gap-3 px-5 py-4"
          style={{ borderBottom: '1px solid var(--line)' }}
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <div
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <History className="h-4.5 w-4.5" />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h3 className="m-0 text-[15.5px] font-extrabold">版本更新日志</h3>
                <span
                  className="mono rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  v{data?.current_version || '0.9.2'}
                </span>
              </div>
              <div className="mt-0.5 text-[11.5px]" style={{ color: 'var(--muted)' }}>
                查看 NekoPilot 各版本特性迭代与安全能力增强（Git 提交记录请前往「实时审计 → Git 改动」）
              </div>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            className="neko-btn neko-btn-soft shrink-0 p-1.5"
            aria-label="关闭"
            data-tooltip="关闭"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-3.5">
          {loading && !data ? (
            <div className="neko-subbox py-10 text-center text-xs" style={{ color: 'var(--muted)' }}>
              正在加载版本更新日志...
            </div>
          ) : (
            (data?.releases ?? []).map((rel) => (
              <div key={rel.version} className="neko-subbox p-4 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span
                      className="mono inline-flex items-center gap-1 rounded-lg px-2.5 py-0.5 text-xs font-extrabold"
                      style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                    >
                      <Sparkles className="h-3 w-3" />v{rel.version}
                    </span>
                    <span className="text-[13.5px] font-bold">{rel.title}</span>
                  </div>
                  <span className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                    {rel.date}
                  </span>
                </div>
                <ul className="m-0 pl-4 space-y-1.5 text-xs leading-relaxed">
                  {rel.highlights.map((item, i) => (
                    <li key={i} style={{ color: 'var(--ink)' }}>
                      {item}
                    </li>
                  ))}
                </ul>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
