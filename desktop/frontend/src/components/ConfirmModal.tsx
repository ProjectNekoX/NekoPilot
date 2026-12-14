import { useEffect } from 'react'
import { createPortal } from 'react-dom'
import { AlertTriangle, Trash2, X } from 'lucide-react'

export interface ConfirmModalState {
  title: string
  description: string
  detail?: string
  confirmLabel?: string
  cancelLabel?: string
  tone?: 'danger' | 'warn'
  onConfirm: () => void | Promise<void>
}

interface Props {
  state: ConfirmModalState | null
  busy?: boolean
  onCancel: () => void
  onConfirm: () => void
}

export default function ConfirmModal({ state, busy = false, onCancel, onConfirm }: Props) {
  useEffect(() => {
    if (!state) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) {
        onCancel()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [state, busy, onCancel])

  if (!state) return null

  const isWarn = state.tone === 'warn'
  const accentColor = isWarn ? 'var(--warn)' : 'var(--bad)'
  const accentSoft = isWarn ? 'var(--warn-soft)' : 'var(--bad-soft)'
  const Icon = isWarn ? AlertTriangle : Trash2

  return createPortal(
    <div
      className="fixed z-[120] flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label={state.title}
      style={{
        top: 0,
        right: 0,
        bottom: 0,
        left: 'var(--rail)',
        margin: 0,
        background: 'rgba(12, 10, 32, 0.56)',
        backdropFilter: 'blur(7px)',
      }}
      onClick={() => {
        if (!busy) onCancel()
      }}
    >
      <div
        className="neko-card w-full max-w-md space-y-4 p-5"
        style={{
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-start gap-3 min-w-0">
            <div
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl"
              style={{
                background: accentSoft,
                color: accentColor,
                border: `1px solid ${isWarn ? 'rgba(217, 119, 6, 0.28)' : 'rgba(220, 53, 69, 0.28)'}`,
              }}
            >
              <Icon className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h3 className="m-0 text-[15px] font-extrabold leading-snug">{state.title}</h3>
              <p className="m-0 mt-1 text-xs leading-relaxed" style={{ color: 'var(--muted)' }}>
                {state.description}
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={onCancel}
            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition hover:brightness-110"
            style={{
              padding: 0,
              background: 'var(--surface-soft)',
              color: 'var(--ink)',
              border: '1px solid var(--line)',
              cursor: busy ? 'not-allowed' : 'pointer',
            }}
            aria-label="关闭确认框"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>

        {state.detail && (
          <div
            className="neko-subbox mono break-all px-3 py-2 text-[11.5px] font-semibold select-text"
            style={{ color: 'var(--ink)' }}
          >
            {state.detail}
          </div>
        )}

        <div className="flex items-center justify-end gap-2 pt-1">
          <button
            type="button"
            disabled={busy}
            onClick={onCancel}
            className="neko-btn neko-btn-soft py-1.5 px-3.5 text-xs"
          >
            {state.cancelLabel || '取消'}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={onConfirm}
            className="neko-btn py-1.5 px-4 text-xs font-bold"
            style={{
              background: accentColor,
              color: '#ffffff',
              borderColor: 'transparent',
            }}
          >
            {busy ? '处理中...' : state.confirmLabel || '确认执行'}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
