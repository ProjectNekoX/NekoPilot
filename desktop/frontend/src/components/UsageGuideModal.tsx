import { useEffect, useState } from 'react'
import {
  Activity,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Globe,
  KeyRound,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Terminal,
  X,
  Zap,
} from 'lucide-react'
import type { AppConfig, EngineState, HealthSnapshot, TunnelStatus } from '../types'

export type GuideTabKey = 'dashboard' | 'sandbox' | 'audit' | 'logs' | 'tunnel' | 'settings'

interface Props {
  open: boolean
  config: AppConfig | null
  engineState: EngineState
  health: HealthSnapshot | null
  tunnelStatus: TunnelStatus
  onClose: (markSeen?: boolean) => void
  onNavigate: (tab: GuideTabKey) => void
}

const STEPS = [
  { key: 'engine', title: '引擎与沙箱', icon: ShieldCheck },
  { key: 'tunnel', title: '接入与隧道', icon: Globe },
  { key: 'auth', title: '鉴权与 2FA', icon: KeyRound },
  { key: 'safety', title: '安全与排障', icon: ShieldAlert },
] as const

const LOCAL_HOST = 'http:' + '//127.0.0.1'

export default function UsageGuideModal({
  open,
  config,
  engineState,
  health,
  tunnelStatus,
  onClose,
  onNavigate,
}: Props) {
  const [step, setStep] = useState(0)

  useEffect(() => {
    if (!open) return
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose(true)
    }
    window.addEventListener('keydown', handleKey)
    return () => window.removeEventListener('keydown', handleKey)
  }, [open, onClose])

  if (!open) return null

  const port = config?.server.port ?? 8765
  const adminPort = config?.server.admin_port ?? 8766
  const localDataUrl = `${LOCAL_HOST}:${port}/mcp`
  const localAdminUrl = `${LOCAL_HOST}:${adminPort}`
  const publicUrl = (tunnelStatus.public_url || config?.server.public_base_url || '')
    .trim()
    .replace(/\/+$/, '')
  const isTurbo = Boolean(health?.turbo_mode ?? config?.server.turbo_mode)
  const enabledModules: string[] = []
  if (config?.modules.filesystem.enabled) enabledModules.push('filesystem')
  if (config?.modules.terminal.enabled) enabledModules.push('terminal')
  if (config?.modules.gui.enabled) enabledModules.push('gui')
  if (config?.modules.system.enabled) enabledModules.push('system')

  const jumpTo = (target: GuideTabKey) => {
    onNavigate(target)
    onClose(true)
  }

  return (
    <div
      className="fixed z-50 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-label="NekoPilot 使用引导"
      style={{
        top: 0,
        right: 0,
        bottom: 0,
        left: 'var(--rail)',
        margin: 0,
        background: 'rgba(12, 10, 32, 0.58)',
        backdropFilter: 'blur(7px)',
      }}
      onClick={() => onClose(true)}
    >
      <div
        className="neko-card flex w-full max-w-[760px] flex-col gap-5 p-7"
        style={{
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
          width: '760px',
          maxWidth: 'calc(100vw - var(--rail) - 48px)',
          height: '580px',
          maxHeight: 'calc(100vh - 48px)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-3.5">
            <div
              className="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <BookOpen className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2.5">
                <h3 className="m-0 text-lg font-extrabold tracking-tight">
                  NekoPilot 快速使用引导
                </h3>
                <span
                  className="rounded-full px-2.5 py-0.5 text-xs font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  v0.9.1
                </span>
              </div>
              <p className="m-0 mt-1 text-sm" style={{ color: 'var(--muted)' }}>
                4 步完成本地 MCP 引擎检查、公网隧道配置、Web 智能体授权与安全防线设置
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onClose(true)}
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full transition hover:brightness-110"
            style={{
              padding: 0,
              background: 'var(--surface-soft)',
              color: 'var(--ink)',
              border: '1px solid var(--line)',
              cursor: 'pointer',
            }}
            title="关闭引导 (Esc)"
            aria-label="关闭引导"
          >
            <X className="h-4 w-4 shrink-0" strokeWidth={2.2} />
          </button>
        </div>

        {/* Stepper */}
        <div className="grid grid-cols-4 gap-2.5">
          {STEPS.map((item, idx) => {
            const Icon = item.icon
            const active = idx === step
            const passed = idx < step
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => setStep(idx)}
                className="flex items-center justify-center gap-2 rounded-xl px-3 py-2.5 text-left text-[13.5px] font-bold transition"
                style={{
                  background: active
                    ? 'var(--accent)'
                    : passed
                      ? 'var(--good-soft)'
                      : 'var(--surface-soft)',
                  color: active ? '#ffffff' : passed ? 'var(--good)' : 'var(--muted)',
                  border: active ? '1px solid transparent' : '1px solid var(--line)',
                  cursor: 'pointer',
                }}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span className="truncate">
                  {idx + 1}. {item.title}
                </span>
              </button>
            )
          })}
        </div>

        {/* Step Body */}
        <div className="min-h-0 flex-1 overflow-y-auto pr-1 text-sm">
          {step === 0 && (
            <div className="space-y-4">
              <div className="neko-subbox space-y-3 p-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-bold">当前引擎状态</span>
                  <span
                    className="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-bold"
                    style={{
                      background: engineState.running ? 'var(--good-soft)' : 'var(--warn-soft)',
                      color: engineState.running ? 'var(--good)' : 'var(--warn)',
                    }}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    {engineState.running ? `运行中 (PID ${engineState.pid})` : '尚未启动'}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-3 pt-0.5">
                  <div
                    className="rounded-xl p-3"
                    style={{ background: 'var(--surface)', border: '1px solid var(--line)' }}
                  >
                    <div className="text-xs" style={{ color: 'var(--muted)' }}>
                      数据面端口（供智能体连接）
                    </div>
                    <code
                      className="mono mt-1.5 block text-[13px] font-bold"
                      style={{ color: 'var(--accent)' }}
                    >
                      {localDataUrl}
                    </code>
                  </div>
                  <div
                    className="rounded-xl p-3"
                    style={{ background: 'var(--surface)', border: '1px solid var(--line)' }}
                  >
                    <div className="text-xs" style={{ color: 'var(--muted)' }}>
                      管理面端口（仅本机隔离）
                    </div>
                    <code
                      className="mono mt-1.5 block text-[13px] font-bold"
                      style={{ color: 'var(--good)' }}
                    >
                      {localAdminUrl}
                    </code>
                  </div>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <span className="text-[13px]" style={{ color: 'var(--muted)' }}>
                    已启用能力模块
                  </span>
                  <div className="flex flex-wrap gap-1.5">
                    {enabledModules.length > 0 ? (
                      enabledModules.map((m) => (
                        <span
                          key={m}
                          className="rounded-full px-2.5 py-0.5 text-xs font-bold"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          {m}
                        </span>
                      ))
                    ) : (
                      <span className="text-xs" style={{ color: 'var(--muted)' }}>
                        暂无已启用模块
                      </span>
                    )}
                  </div>
                </div>
              </div>

              <p className="m-0 text-sm leading-relaxed" style={{ color: 'var(--muted)' }}>
                <strong style={{ color: 'var(--ink)' }}>推荐起步配置：</strong>
                默认已开启 <code className="mono text-[13px]">filesystem</code>（限定在{' '}
                <code className="mono text-[13px]">sandbox_workspace</code>）与{' '}
                <code className="mono text-[13px]">system</code>。如需让智能体执行命令或操作窗口，可在「沙箱策略」按需勾选{' '}
                <code className="mono text-[13px]">terminal</code> /{' '}
                <code className="mono text-[13px]">gui</code> 并配置白名单。
              </p>

              <div className="flex flex-wrap gap-2.5 pt-1">
                <button
                  type="button"
                  onClick={() => jumpTo('dashboard')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  前往总览 <ArrowRight className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => jumpTo('sandbox')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  <Sliders className="h-4 w-4" /> 配置沙箱策略
                </button>
              </div>
            </div>
          )}

          {step === 1 && (
            <div className="space-y-4">
              <div className="neko-subbox space-y-2.5 p-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-bold">当前接入地址</span>
                  <span
                    className="rounded-full px-3 py-0.5 text-xs font-bold"
                    style={{
                      background: publicUrl ? 'var(--good-soft)' : 'var(--surface-soft)',
                      color: publicUrl ? 'var(--good)' : 'var(--muted)',
                    }}
                  >
                    {publicUrl ? '已配置公网地址' : '仅本机回环'}
                  </span>
                </div>
                <code
                  className="mono block rounded-lg px-3.5 py-2.5 text-[13px] font-semibold break-all"
                  style={{ background: 'var(--surface)', color: 'var(--accent)' }}
                >
                  {publicUrl ? `${publicUrl}/mcp` : localDataUrl}
                </code>
              </div>

              <div className="grid grid-cols-2 gap-3.5">
                <div className="neko-subbox space-y-2 p-4">
                  <div className="text-sm font-bold">方式 A：本地客户端直连</div>
                  <p className="m-0 text-[13.5px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    本机运行的 MCP 客户端或本地前端，直接填写{' '}
                    <code className="mono text-[13px]">{localDataUrl}</code>（兼容{' '}
                    <code className="mono text-[13px]">/sse</code>），无需开启隧道。
                  </p>
                </div>
                <div className="neko-subbox space-y-2 p-4">
                  <div className="text-sm font-bold">方式 B：云端 Web 智能体接入</div>
                  <p className="m-0 text-[13.5px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    Gemini / ChatGPT / Claude 等云端平台需要公网 HTTPS。前往「公网隧道」一键启动
                    Cloudflare Tunnel / FRP，或用 cpolar 仅映射 <strong>{port}</strong> 端口并填入{' '}
                    <code className="mono text-[13px]">public_base_url</code>。
                  </p>
                </div>
              </div>

              <div
                className="rounded-xl px-4 py-3 text-[13.5px] leading-relaxed"
                style={{
                  background: 'var(--warn-soft)',
                  color: 'var(--warn)',
                  border: '1px solid rgba(217, 119, 6, 0.28)',
                }}
              >
                安全提醒：请<strong>只映射数据面端口 {port}</strong>，切勿将管理面端口{' '}
                <strong>{adminPort}</strong> 暴露到公网。
              </div>

              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  onClick={() => jumpTo('tunnel')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  <Globe className="h-4 w-4" /> 前往公网隧道
                </button>
                <button
                  type="button"
                  onClick={() => jumpTo('settings')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  设置 Public Base URL
                </button>
              </div>
            </div>
          )}

          {step === 2 && (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-3.5">
                <div className="neko-subbox space-y-2 p-4">
                  <div className="flex items-center gap-2 text-sm font-bold">
                    <KeyRound className="h-4 w-4" style={{ color: 'var(--accent)' }} />
                    <span>OAuth 2.1 自动发现（推荐）</span>
                  </div>
                  <ol
                    className="m-0 list-decimal space-y-1.5 pl-4 text-[13.5px] leading-relaxed"
                    style={{ color: 'var(--muted)' }}
                  >
                    <li>
                      在 Web 智能体中添加自定义 MCP，填入公网{' '}
                      <code className="mono text-[13px]">/mcp</code> 地址。
                    </li>
                    <li>浏览器自动跳转至 NekoPilot 授权页。</li>
                    <li>
                      输入总览页显示的 <strong>6 位确认码</strong> 完成授权。
                    </li>
                  </ol>
                </div>
                <div className="neko-subbox space-y-2 p-4">
                  <div className="flex items-center gap-2 text-sm font-bold">
                    <ShieldCheck className="h-4 w-4" style={{ color: 'var(--good)' }} />
                    <span>Bearer Token + 新设备 2FA</span>
                  </div>
                  <ol
                    className="m-0 list-decimal space-y-1.5 pl-4 text-[13.5px] leading-relaxed"
                    style={{ color: 'var(--muted)' }}
                  >
                    <li>
                      在总览页复制主 Bearer Token，以{' '}
                      <code className="mono text-[13px]">Authorization: Bearer ...</code> 传入。
                    </li>
                    <li>
                      新设备首次连接时，桌面端会弹出<strong>二次确认弹窗</strong>。
                    </li>
                    <li>核对来源 IP 与应用名后点击「允许并加入信任名单」。</li>
                  </ol>
                </div>
              </div>

              <div
                className="rounded-xl px-4 py-3 text-[13.5px] leading-relaxed"
                style={{
                  background: 'var(--good-soft)',
                  color: 'var(--good)',
                  border: '1px solid rgba(14, 165, 122, 0.28)',
                }}
              >
                密钥隔离：Token、OAuth 确认码与静态 Client Secret 均自动保存在本地{' '}
                <code className="mono text-[13px]">.env</code> 中，
                <code className="mono text-[13px]">config.yaml</code>{' '}
                不留明文；支持在总览页随时一键轮换。
              </div>

              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  onClick={() => jumpTo('dashboard')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  在总览页查看确认码与 Token <ArrowRight className="h-4 w-4" />
                </button>
              </div>
            </div>
          )}

          {step === 3 && (
            <div className="space-y-4">
              <div className="neko-subbox space-y-3.5 p-4">
                <div className="flex items-start gap-3">
                  <ShieldAlert
                    className="mt-0.5 h-4 w-4 shrink-0"
                    style={{ color: 'var(--bad)' }}
                  />
                  <div>
                    <div className="text-sm font-bold">全局急停热键：Ctrl + Alt + Shift + K</div>
                    <p
                      className="m-0 mt-1 text-[13.5px] leading-relaxed"
                      style={{ color: 'var(--muted)' }}
                    >
                      任意时刻按下急停热键（或点击左侧栏「一键急停」），将立即熔断所有远端请求并终止正在运行的子进程。
                    </p>
                  </div>
                </div>
                <div className="flex items-start gap-3">
                  <Zap
                    className="mt-0.5 h-4 w-4 shrink-0"
                    style={{ color: isTurbo ? 'var(--warn)' : 'var(--accent)' }}
                  />
                  <div>
                    <div className="text-sm font-bold">
                      Turbo 无限制模式（当前：{isTurbo ? '已开启' : '未开启'}）
                    </div>
                    <p
                      className="m-0 mt-1 text-[13.5px] leading-relaxed"
                      style={{ color: 'var(--muted)' }}
                    >
                      仅在需要全盘读写、任意 PowerShell/CMD（
                      <code className="mono text-[13px]">term_run_shell</code>
                      ）或全屏截屏/OCR 时按需开启；即使在 Turbo 下，删除操作仍默认走软删除（
                      <code className="mono text-[13px]">.cache/trash</code>
                      ），且不自动暴露进程命令行。
                    </p>
                  </div>
                </div>
                <div className="flex items-start gap-3">
                  <Terminal
                    className="mt-0.5 h-4 w-4 shrink-0"
                    style={{ color: 'var(--good)' }}
                  />
                  <div>
                    <div className="text-sm font-bold">实时审计与排障</div>
                    <p
                      className="m-0 mt-1 text-[13.5px] leading-relaxed"
                      style={{ color: 'var(--muted)' }}
                    >
                      「实时审计」可查看每次工具调用的放行/拦截原因；「引擎日志」实时展示{' '}
                      <code className="mono text-[13px]">[stdout]</code> /{' '}
                      <code className="mono text-[13px]">[stderr]</code> 并自动落盘至{' '}
                      <code className="mono text-[13px]">logs/server.log</code>（5MB 轮转）。
                    </p>
                  </div>
                </div>
                <div className="flex items-start gap-3">
                  <ShieldCheck
                    className="mt-0.5 h-4 w-4 shrink-0"
                    style={{ color: 'var(--accent)' }}
                  />
                  <div>
                    <div className="text-sm font-bold">实用提示（后台启动 / 网页端视觉 / UAC）</div>
                    <p
                      className="m-0 mt-1 text-[13.5px] leading-relaxed"
                      style={{ color: 'var(--muted)' }}
                    >
                      启动常驻应用请使用 <code className="mono text-[13px]">sys_launch_app</code>
                      （临时 PowerShell 退出会回收子进程）；网页端无法显示截图时优先使用{' '}
                      <code className="mono text-[13px]">gui_ocr_window</code> / UI 树；需管理员权限的应用请在「沙箱策略」开启{' '}
                      <code className="mono text-[13px]">allow_elevated_launch</code>（或单应用提权），并在「设置」启用管理员模式即可免 UAC 静默直开。
                    </p>
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap gap-2.5">
                <button
                  type="button"
                  onClick={() => jumpTo('audit')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  <Activity className="h-4 w-4" /> 查看实时审计
                </button>
                <button
                  type="button"
                  onClick={() => jumpTo('logs')}
                  className="neko-btn neko-btn-soft text-[13.5px]"
                >
                  <Terminal className="h-4 w-4" /> 查看引擎日志
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Footer Controls */}
        <div
          className="flex items-center justify-between gap-3 pt-3.5"
          style={{ borderTop: '1px solid var(--line)' }}
        >
          <span className="text-xs" style={{ color: 'var(--muted)' }}>
            随时可点击右上角「使用引导」图标重新打开
          </span>
          <div className="flex items-center gap-2.5">
            {step > 0 && (
              <button
                type="button"
                onClick={() => setStep((s) => Math.max(0, s - 1))}
                className="neko-btn neko-btn-soft text-[13.5px]"
              >
                <ChevronLeft className="h-4 w-4" /> 上一步
              </button>
            )}
            {step < STEPS.length - 1 ? (
              <button
                type="button"
                onClick={() => setStep((s) => Math.min(STEPS.length - 1, s + 1))}
                className="neko-btn neko-btn-primary text-[13.5px]"
              >
                下一步 <ChevronRight className="h-4 w-4" />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => onClose(true)}
                className="neko-btn neko-btn-primary text-[13.5px]"
              >
                <CheckCircle2 className="h-4 w-4" /> 开始使用
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
