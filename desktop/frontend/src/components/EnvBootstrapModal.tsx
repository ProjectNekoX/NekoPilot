import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Loader2,
  Play,
  RefreshCw,
  Terminal,
  X,
  XCircle,
} from 'lucide-react'
import type { BootstrapState, RuntimeEnvStatus } from '../types'
import { backend } from '../wailsBridge'

interface Props {
  open: boolean
  envStatus: RuntimeEnvStatus | null
  bootstrapState: BootstrapState | null
  onRefreshEnv: () => Promise<void>
  onBootstrapStateChange: (st: BootstrapState) => void
  onNotify: (type: 'ok' | 'err', text: string) => void
  onClose: () => void
}

export default function EnvBootstrapModal({
  open,
  envStatus,
  bootstrapState,
  onRefreshEnv,
  onBootstrapStateChange,
  onNotify,
  onClose,
}: Props) {
  const [useChinaMirror, setUseChinaMirror] = useState(true)
  const [starting, setStarting] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const logsEndRef = useRef<HTMLDivElement | null>(null)

  const env = bootstrapState?.env?.checked_at ? bootstrapState.env : envStatus
  const status = bootstrapState?.status || 'idle'
  const isRunning = starting || status === 'running'
  const logs = bootstrapState?.logs ?? []

  useEffect(() => {
    if (!open) return
    logsEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [open, logs.length])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isRunning) onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, isRunning, onClose])

  if (!open) return null

  const handleStart = async () => {
    if (!backend.isAvailable() || isRunning) return
    setStarting(true)
    try {
      const st = await backend.startEnvBootstrap({
        use_china_mirror: useChinaMirror,
        force_reinstall: false,
      })
      onBootstrapStateChange(st)
      if (st.status === 'done' && st.env?.ready) {
        onNotify('ok', '本地 MCP 引擎环境初始化完成，已自动启动服务')
      } else if (st.error) {
        onNotify('err', st.error)
      }
    } catch (e) {
      onNotify('err', `环境初始化失败：${String(e)}`)
    } finally {
      setStarting(false)
    }
  }

  const handleCancel = async () => {
    if (!backend.isAvailable()) return
    try {
      const st = await backend.cancelEnvBootstrap()
      onBootstrapStateChange(st)
      onNotify('ok', '已请求取消环境初始化')
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const handleRecheck = async () => {
    if (refreshing || isRunning) return
    setRefreshing(true)
    try {
      await onRefreshEnv()
    } finally {
      setRefreshing(false)
    }
  }

  const runtimeBadge = (() => {
    if (env?.ready) {
      return { bg: 'var(--good-soft)', color: 'var(--good)', text: '环境已就绪' }
    }
    if (isRunning) {
      return { bg: 'var(--accent-soft)', color: 'var(--accent)', text: '正在初始化...' }
    }
    return { bg: 'var(--warn-soft)', color: 'var(--warn)', text: '需要初始化引擎环境' }
  })()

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
        if (e.target === e.currentTarget && !isRunning) onClose()
      }}
    >
      <div
        className="neko-card relative flex w-full max-w-[660px] flex-col overflow-hidden p-0"
        style={{
          maxHeight: '84vh',
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
        }}
      >
        {isRunning && <div className="neko-loading-bar" />}

        {/* Header */}
        <div
          className="flex items-center justify-between gap-3 px-5 py-4"
          style={{ borderBottom: '1px solid var(--line)' }}
        >
          <div className="flex items-center gap-3 min-w-0">
            <div
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <Cpu className="h-4.5 w-4.5" />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="m-0 text-[15.5px] font-extrabold tracking-tight">
                  本地 Python 引擎一键初始化
                </h3>
                <span
                  className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                  style={{ background: runtimeBadge.bg, color: runtimeBadge.color }}
                >
                  {runtimeBadge.text}
                </span>
              </div>
              <div className="mt-0.5 text-[11.5px]" style={{ color: 'var(--muted)' }}>
                自动创建隔离虚拟环境并安装 MCP 引擎依赖（所有缓存均收拢在 .cache 下，不污染系统）
              </div>
            </div>
          </div>

          <button
            type="button"
            disabled={isRunning}
            onClick={onClose}
            className="neko-btn neko-btn-soft shrink-0 p-1.5"
            aria-label="关闭"
            data-tooltip={isRunning ? '初始化进行中，请先取消后再关闭' : '稍后再说 (Esc)'}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-3.5 text-xs">
          {/* Diagnostic Summary */}
          <div
            className="rounded-xl p-3.5 space-y-2"
            style={{
              background: env?.ready ? 'var(--good-soft)' : 'var(--surface-soft)',
              border: env?.ready
                ? '1px solid rgba(14, 165, 122, 0.32)'
                : '1px solid var(--line)',
            }}
          >
            <div className="flex items-start gap-2">
              {env?.ready ? (
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" style={{ color: 'var(--good)' }} />
              ) : (
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" style={{ color: 'var(--warn)' }} />
              )}
              <div className="min-w-0 flex-1">
                <div className="font-bold">
                  {env?.summary || '正在检测本地 Python 运行时状态...'}
                </div>
                <div className="mt-1.5 flex flex-wrap gap-1.5 text-[10.5px]">
                  <span
                    className="mono rounded-md px-2 py-0.5"
                    style={{ background: 'var(--surface-strong)', border: '1px solid var(--line)' }}
                  >
                    便携运行时：{env?.has_portable_runtime ? '已内置' : '未内置'}
                  </span>
                  <span
                    className="mono rounded-md px-2 py-0.5"
                    style={{ background: 'var(--surface-strong)', border: '1px solid var(--line)' }}
                  >
                    项目 .venv：{env?.has_venv ? '已存在' : '未创建'}
                  </span>
                  <span
                    className="mono rounded-md px-2 py-0.5"
                    style={{ background: 'var(--surface-strong)', border: '1px solid var(--line)' }}
                  >
                    系统 Python：
                    {env?.has_system_python
                      ? `v${env.system_python_version}`
                      : env?.system_python_version
                        ? `v${env.system_python_version} (需 3.11+)`
                        : '未安装（将自动经 uv 拉取 3.11）'}
                  </span>
                </div>
              </div>
            </div>
          </div>

          {/* Mirror Toggle */}
          {!env?.ready && (
            <div className="neko-subbox flex items-center justify-between gap-3 px-3.5 py-2.5">
              <div className="min-w-0">
                <div className="font-semibold">使用国内 PyPI 镜像源加速（清华 TUNA）</div>
                <div className="mt-0.5 text-[11px]" style={{ color: 'var(--muted)' }}>
                  大幅提升国内网络环境下依赖包下载速度；海外网络或自带代理可关闭以使用官方 PyPI
                </div>
              </div>
              <button
                type="button"
                role="switch"
                disabled={isRunning}
                aria-checked={useChinaMirror}
                aria-label="使用国内 PyPI 镜像源加速"
                onClick={() => setUseChinaMirror((v) => !v)}
                className="neko-switch"
              >
                <span />
              </button>
            </div>
          )}

          {/* Progress Bar */}
          {(isRunning || status === 'done' || status === 'error') && (
            <div className="neko-subbox p-3 space-y-2">
              <div className="flex items-center justify-between gap-2 text-[11.5px] font-semibold">
                <span className="truncate">{bootstrapState?.message || '准备初始化...'}</span>
                <span className="mono shrink-0" style={{ color: 'var(--muted)' }}>
                  {Math.round(bootstrapState?.progress_pct || 0)}%
                </span>
              </div>
              <div
                className="h-2 w-full overflow-hidden rounded-full"
                style={{ background: 'var(--surface-strong)' }}
              >
                <div
                  className="h-full rounded-full transition-all duration-300"
                  style={{
                    width: `${Math.max(4, Math.min(100, bootstrapState?.progress_pct || 0))}%`,
                    background:
                      status === 'error'
                        ? 'var(--bad)'
                        : status === 'done'
                          ? 'var(--good)'
                          : 'linear-gradient(90deg, var(--accent), var(--accent-2))',
                  }}
                />
              </div>
              {status === 'error' && bootstrapState?.error && (
                <div className="text-[11px] leading-relaxed" style={{ color: 'var(--bad)' }}>
                  {bootstrapState.error}
                </div>
              )}
            </div>
          )}

          {/* Live Logs */}
          {logs.length > 0 && (
            <div className="space-y-1.5">
              <div
                className="flex items-center gap-1.5 text-[11px] font-semibold"
                style={{ color: 'var(--muted)' }}
              >
                <Terminal className="h-3.5 w-3.5" />
                <span>实时部署日志 ({logs.length} 行)</span>
              </div>
              <div
                className="mono max-h-48 overflow-y-auto rounded-xl p-3 text-[11px] leading-relaxed select-text"
                style={{
                  background: 'var(--surface-soft)',
                  border: '1px solid var(--line)',
                  color: 'var(--ink)',
                }}
              >
                {logs.map((ln, idx) => (
                  <div key={idx} className="whitespace-pre-wrap break-all">
                    {ln}
                  </div>
                ))}
                <div ref={logsEndRef} />
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div
          className="flex flex-wrap items-center justify-between gap-2 px-5 py-3.5"
          style={{ borderTop: '1px solid var(--line)' }}
        >
          <button
            type="button"
            disabled={isRunning || refreshing}
            onClick={() => void handleRecheck()}
            className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
            重新检测环境
          </button>

          <div className="flex items-center gap-2">
            {isRunning && (
              <button
                type="button"
                onClick={() => void handleCancel()}
                className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                style={{ color: 'var(--bad)' }}
              >
                <XCircle className="h-3.5 w-3.5" /> 取消
              </button>
            )}
            {env?.ready ? (
              <button
                type="button"
                onClick={onClose}
                className="neko-btn neko-btn-primary py-1.5 px-4 text-xs"
              >
                <CheckCircle2 className="h-3.5 w-3.5" /> 完成并进入控制台
              </button>
            ) : (
              <button
                type="button"
                disabled={isRunning || !env?.can_auto_bootstrap}
                onClick={() => void handleStart()}
                className="neko-btn neko-btn-primary py-1.5 px-4 text-xs"
              >
                {isRunning ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Play className="h-3.5 w-3.5" />
                )}
                {isRunning ? '正在部署环境...' : '一键初始化并启动引擎'}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
