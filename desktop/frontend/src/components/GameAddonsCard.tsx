import { useCallback, useEffect, useRef, useState } from 'react'
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cpu,
  Download,
  Loader2,
  RefreshCw,
  Square,
  Terminal,
  XCircle,
} from 'lucide-react'
import type { GameAddonItem, GameAddonsStatus } from '../types'
import { backend } from '../wailsBridge'

function PillSwitch({
  checked,
  disabled,
  onChange,
  label,
}: {
  checked: boolean
  disabled?: boolean
  onChange: (next: boolean) => void
  label: string
}) {
  return (
    <button
      type="button"
      role="switch"
      disabled={disabled}
      aria-checked={checked}
      aria-label={label}
      onClick={() => !disabled && onChange(!checked)}
      className={`neko-switch ${disabled ? 'opacity-50 cursor-not-allowed' : ''}`}
    >
      <span />
    </button>
  )
}

interface Props {
  onNotify: (type: 'ok' | 'err', text: string) => void
}

export default function GameAddonsCard({ onNotify }: Props) {
  const [status, setStatus] = useState<GameAddonsStatus | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)
  const [useChinaMirror, setUseChinaMirror] = useState(true)
  const [expandedLogs, setExpandedLogs] = useState<Record<string, boolean>>({})

  const prevInstallingRef = useRef<Record<string, boolean>>({})

  const fetchStatus = useCallback(
    async (silent = false) => {
      if (!backend.isAvailable()) return
      if (!silent) setLoading(true)
      try {
        const res = await backend.getGameAddonsStatus()
        // Notify user once when an installing addon finishes or fails
        for (const item of res.addons ?? []) {
          const wasInstalling = Boolean(prevInstallingRef.current[item.id])
          if (wasInstalling && !item.installing) {
            if (item.installed && item.enabled) {
              onNotify('ok', `${item.name} 已下载安装并自动启用${item.version ? ` (v${item.version})` : ''}`)
            } else if (item.status === 'error') {
              onNotify('err', item.last_error || `${item.name} 安装失败`)
            }
          }
          prevInstallingRef.current[item.id] = item.installing
        }
        setStatus(res)
        setError('')
      } catch (e) {
        const msg = String(e)
        setError(msg)
        if (!silent) {
          onNotify('err', msg)
        }
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [onNotify],
  )

  useEffect(() => {
    void fetchStatus(true)
  }, [fetchStatus])

  // Poll every 1.2s while any addon is actively downloading / installing
  useEffect(() => {
    if (!status?.any_installing) return
    const timer = window.setInterval(() => {
      void fetchStatus(true)
    }, 1200)
    return () => window.clearInterval(timer)
  }, [status?.any_installing, fetchStatus])

  const handleInstall = async (addon: GameAddonItem) => {
    if (!backend.isAvailable()) return
    setBusyId(addon.id)
    setExpandedLogs((prev) => ({ ...prev, [addon.id]: true }))
    try {
      const res = await backend.installGameAddon(addon.id, true, useChinaMirror)
      setStatus(res.status)
      for (const item of res.status.addons ?? []) {
        prevInstallingRef.current[item.id] = item.installing
      }
      onNotify(res.ok ? 'ok' : 'err', res.message || `已触发 ${addon.name} 安装`)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusyId(null)
    }
  }

  const handleCancel = async (addon: GameAddonItem) => {
    if (!backend.isAvailable()) return
    setBusyId(addon.id)
    try {
      const res = await backend.cancelGameAddon(addon.id)
      setStatus(res.status)
      for (const item of res.status.addons ?? []) {
        prevInstallingRef.current[item.id] = item.installing
      }
      onNotify('ok', res.message || `已取消 ${addon.name} 安装`)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusyId(null)
    }
  }

  const handleToggle = async (addon: GameAddonItem, checked: boolean) => {
    if (!backend.isAvailable()) return
    if (addon.installing) return
    // Flipping ON an uninstalled add-on directly triggers one-click download & enable!
    if (checked && !addon.installed) {
      await handleInstall(addon)
      return
    }
    setBusyId(addon.id)
    try {
      const res = await backend.toggleGameAddon(addon.id, checked)
      setStatus(res.status)
      if (res.needs_install) {
        await handleInstall(addon)
        return
      }
      onNotify(res.ok ? 'ok' : 'err', res.message)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusyId(null)
    }
  }

  const addons = status?.addons ?? []
  const activeCount = addons.filter((a) => a.active).length

  return (
    <section id="tour-settings-game-addons" className="neko-card space-y-3 scroll-mt-3">
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            <Cpu className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0 text-[13.5px] font-bold">游戏感知加速组件（DXGI · OpenCV · ONNX）</h2>
              <span
                className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                style={{
                  background: activeCount > 0 ? 'var(--good-soft)' : 'var(--surface-soft)',
                  color: activeCount > 0 ? 'var(--good)' : 'var(--muted)',
                }}
              >
                {status?.any_installing
                  ? '正在后台下载安装...'
                  : activeCount > 0
                    ? `已启用 ${activeCount} / ${addons.length}`
                    : '默认轻量模式（按需开启）'}
              </span>
            </div>
            <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
              按需一键下载至项目独立运行环境并立即启用，无需重启引擎；下载缓存统一存放于项目 .cache/pip
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <label
            className="flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-medium cursor-pointer select-none"
            style={{ background: 'var(--surface-soft)', color: 'var(--ink-soft)' }}
            title="使用清华大学 PyPI 镜像站加速下载"
          >
            <input
              type="checkbox"
              className="accent-[var(--accent)]"
              checked={useChinaMirror}
              onChange={(e) => setUseChinaMirror(e.target.checked)}
            />
            国内镜像加速
          </label>
          <button
            type="button"
            disabled={loading}
            onClick={() => void fetchStatus(false)}
            className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            刷新状态
          </button>
        </div>
      </div>

      {error && addons.length === 0 ? (
        <div
          className="neko-subbox px-3.5 py-2.5 text-xs flex items-center justify-between gap-2"
          style={{ color: 'var(--muted)' }}
        >
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void fetchStatus(false)}
            className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px] shrink-0"
          >
            重试
          </button>
        </div>
      ) : (
        <div className="space-y-2.5">
          {addons.map((addon) => {
            const isBusy = busyId === addon.id || addon.installing
            const hasLogs = addon.logs && addon.logs.length > 0
            const showLogs = Boolean(expandedLogs[addon.id]) || addon.installing

            let badgeBg = 'var(--surface-soft)'
            let badgeColor = 'var(--muted)'
            let badgeText = '未安装'
            if (addon.installing) {
              badgeBg = 'var(--accent-soft)'
              badgeColor = 'var(--accent)'
              badgeText = '下载安装中...'
            } else if (addon.active) {
              badgeBg = 'var(--good-soft)'
              badgeColor = 'var(--good)'
              badgeText = addon.version ? `已启用 · v${addon.version}` : '已启用 · 生效中'
            } else if (addon.installed) {
              badgeBg = 'var(--surface-soft)'
              badgeColor = 'var(--ink-soft)'
              badgeText = addon.version ? `已安装 v${addon.version} · 已关闭` : '已安装 · 已关闭'
            } else if (addon.status === 'cancelled') {
              badgeBg = 'var(--surface-soft)'
              badgeColor = 'var(--muted)'
              badgeText = '已取消'
            } else if (addon.status === 'error') {
              badgeBg = 'var(--bad-soft)'
              badgeColor = 'var(--bad)'
              badgeText = '安装失败'
            }

            return (
              <div key={addon.id} className="neko-subbox px-3.5 py-3 text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-bold text-[12.5px]">{addon.name}</span>
                      <span
                        className="rounded-md px-1.5 py-0.5 text-[10px] font-mono font-semibold"
                        style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                      >
                        {addon.badge}
                      </span>
                      <span
                        className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                        style={{ background: badgeBg, color: badgeColor }}
                      >
                        {addon.installing && <Loader2 className="h-3 w-3 animate-spin" />}
                        {addon.active && !addon.installing && <CheckCircle2 className="h-3 w-3" />}
                        {addon.status === 'error' && !addon.installing && <XCircle className="h-3 w-3" />}
                        {badgeText}
                      </span>
                      {!addon.installed && (
                        <span className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
                          {addon.approx_size_hint}
                        </span>
                      )}
                    </div>
                    <div className="text-[11px] mt-1 leading-relaxed" style={{ color: 'var(--muted)' }}>
                      {addon.description}
                    </div>
                  </div>

                  <div className="flex items-center gap-2.5 shrink-0">
                    {addon.installing ? (
                      <button
                        type="button"
                        disabled={busyId === addon.id}
                        onClick={() => void handleCancel(addon)}
                        className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                        style={{ color: 'var(--bad)' }}
                      >
                        <Square className="h-3 w-3" />
                        取消安装
                      </button>
                    ) : !addon.installed ? (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void handleInstall(addon)}
                        className="neko-btn neko-btn-primary py-1 px-3 text-[11px]"
                      >
                        {isBusy ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Download className="h-3.5 w-3.5" />
                        )}
                        一键下载并启用
                      </button>
                    ) : null}

                    {hasLogs && (
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedLogs((prev) => ({ ...prev, [addon.id]: !prev[addon.id] }))
                        }
                        className="neko-btn neko-btn-soft py-1 px-2 text-[10.5px]"
                        title="查看安装输出日志"
                      >
                        <Terminal className="h-3 w-3" />
                        日志
                        {showLogs ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
                      </button>
                    )}

                    <PillSwitch
                      label={`切换 ${addon.name}`}
                      checked={addon.active}
                      disabled={isBusy}
                      onChange={(checked) => void handleToggle(addon, checked)}
                    />
                  </div>
                </div>

                {(addon.installing || addon.last_error) && (
                  <div
                    className="rounded-lg px-2.5 py-1.5 text-[11px] flex items-center gap-2"
                    style={{
                      background: addon.last_error ? 'var(--bad-soft)' : 'var(--accent-soft)',
                      color: addon.last_error ? 'var(--bad)' : 'var(--accent)',
                    }}
                  >
                    {addon.installing ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
                    ) : (
                      <XCircle className="h-3.5 w-3.5 shrink-0" />
                    )}
                    <span className="truncate">
                      {addon.last_error || addon.progress_message || '正在下载安装依赖包...'}
                    </span>
                  </div>
                )}

                {showLogs && hasLogs && (
                  <pre
                    className="m-0 max-h-36 overflow-auto rounded-lg p-2.5 text-[10.5px] leading-relaxed font-mono whitespace-pre-wrap break-all"
                    style={{
                      background: 'var(--bg-soft, rgba(15, 23, 42, 0.06))',
                      color: 'var(--ink-soft)',
                    }}
                  >
                    {addon.logs.slice(-24).join('\n')}
                  </pre>
                )}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
