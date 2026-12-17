import { useEffect, useState } from 'react'
import {
  Activity,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Compass,
  Cpu,
  FolderOpen,
  Globe,
  KeyRound,
  Laptop,
  Monitor,
  Radar,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Terminal,
  X,
  Zap,
} from 'lucide-react'
import type { AppConfig, EngineState, HealthSnapshot, TunnelStatus } from '../types'

export type GuideTabKey = 'dashboard' | 'sandbox' | 'tasks' | 'audit' | 'logs' | 'tunnel' | 'settings'

interface Props {
  open: boolean
  config: AppConfig | null
  engineState: EngineState
  health: HealthSnapshot | null
  tunnelStatus: TunnelStatus
  onClose: (markSeen?: boolean) => void
  onNavigate: (tab: GuideTabKey, anchorId?: string) => void
  onStartTour?: () => void
}

const STEPS = [
  { key: 'engine', title: '引擎与沙箱', icon: ShieldCheck },
  { key: 'tunnel', title: '接入与隧道', icon: Globe },
  { key: 'auth', title: '鉴权与设备信任', icon: KeyRound },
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
  onStartTour,
}: Props) {
  const [step, setStep] = useState(0)

  useEffect(() => {
    if (!open) return
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose(true)
      } else if (e.key === 'ArrowRight') {
        setStep((s) => Math.min(STEPS.length - 1, s + 1))
      } else if (e.key === 'ArrowLeft') {
        setStep((s) => Math.max(0, s - 1))
      }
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
  const isAdmin = Boolean(health?.is_admin)
  const dangerousBlockOn = config?.modules.terminal.block_dangerous_commands ?? true

  const moduleCards = [
    {
      key: 'filesystem',
      name: '文件系统 (filesystem)',
      enabled: Boolean(config?.modules.filesystem.enabled),
      icon: FolderOpen,
      desc: '工作区白名单隔离、修改前自动快照 Diff/回滚，删除默认进软删除回收站。',
    },
    {
      key: 'terminal',
      name: '终端命令 (terminal)',
      enabled: Boolean(config?.modules.terminal.enabled),
      icon: Terminal,
      desc: '严格 shell=False 白名单 + 高危指令拦截（含 Turbo 模式与反混淆防护）。',
    },
    {
      key: 'gui',
      name: '桌面操控 (gui)',
      enabled: Boolean(config?.modules.gui.enabled),
      icon: Monitor,
      desc: '后台静默操控、深色自适应 OCR / 视觉桥接、锁屏前置拦截与批量微动作。',
    },
    {
      key: 'system',
      name: '系统管理 (system)',
      enabled: Boolean(config?.modules.system.enabled),
      icon: Cpu,
      desc: '应用别名常驻启动、NekoPilot 进程树防误杀保护、可选免 UAC 提权与受控重启。',
    },
    {
      key: 'browser',
      name: '网页自动化 (browser)',
      enabled: Boolean(config?.modules.browser?.enabled),
      icon: Globe,
      desc: '原生 CDP 托管 Edge/Chrome、@eN 语义快照精确交互，永久隔离 8766 本地管理面。',
    },
  ]

  const jumpTo = (target: GuideTabKey, anchorId?: string) => {
    onNavigate(target, anchorId)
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
        background: 'rgba(12, 10, 32, 0.56)',
        backdropFilter: 'blur(8px)',
      }}
      onClick={() => onClose(true)}
    >
      <div
        className="neko-card flex w-full flex-col gap-4 p-6"
        style={{
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
          width: '780px',
          height: '532px',
          maxWidth: 'calc(100vw - var(--rail) - 44px)',
          maxHeight: 'calc(100vh - 44px)',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-3">
            <div
              className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl"
              style={{
                background: 'linear-gradient(135deg, var(--accent-soft), rgba(32, 191, 174, 0.14))',
                color: 'var(--accent)',
                border: '1px solid var(--line)',
              }}
            >
              <BookOpen className="h-5 w-5" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="m-0 text-[16.5px] font-extrabold tracking-tight">
                  NekoPilot 快速使用引导
                </h3>
                <span
                  className="rounded-full px-2 py-0.5 text-[11px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  v0.9.5
                </span>
                <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  · 右上角图标可随时重开
                </span>
              </div>
              <p className="m-0 mt-0.5 text-[12.5px]" style={{ color: 'var(--muted)' }}>
                4 步了解沙箱模块、公网隧道、设备 ID 信任授权与安全防护机制
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {onStartTour && (
              <button
                type="button"
                onClick={() => {
                  onClose(true)
                  onStartTour()
                }}
                className="neko-btn neko-btn-primary py-1.5 px-3 text-xs"
                data-tooltip="分步高亮界面核心功能，带你快速上手"
              >
                <Compass className="h-3.5 w-3.5" /> 开启操作引导
              </button>
            )}
            <button
              type="button"
              onClick={() => onClose(true)}
              className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition hover:brightness-110"
              style={{
                padding: 0,
                background: 'var(--surface-soft)',
                color: 'var(--ink)',
                border: '1px solid var(--line)',
                cursor: 'pointer',
              }}
              data-tooltip="关闭引导 (Esc)"
              aria-label="关闭引导"
            >
              <X className="h-4 w-4 shrink-0" strokeWidth={2.2} />
            </button>
          </div>
        </div>

        {/* Stepper */}
        <div className="grid grid-cols-4 gap-2">
          {STEPS.map((item, idx) => {
            const Icon = item.icon
            const active = idx === step
            const passed = idx < step
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => setStep(idx)}
                className="flex items-center justify-center gap-1.5 rounded-xl px-2.5 py-2 text-[12.5px] font-bold transition"
                style={{
                  background: active
                    ? 'linear-gradient(135deg, var(--accent), var(--accent-2))'
                    : passed
                      ? 'var(--good-soft)'
                      : 'var(--surface-soft)',
                  color: active ? '#ffffff' : passed ? 'var(--good)' : 'var(--muted)',
                  border: active ? '1px solid transparent' : '1px solid var(--line)',
                  boxShadow: active ? '0 5px 14px rgba(109, 92, 231, 0.24)' : 'none',
                  cursor: 'pointer',
                }}
              >
                <Icon className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">
                  {idx + 1}. {item.title}
                </span>
              </button>
            )
          })}
        </div>

        {/* Step Body */}
        <div className="min-h-0 flex-1 overflow-y-auto pr-0.5">
          {step === 0 && (
            <div className="flex h-full flex-col gap-2.5">
              {/* Engine & Dual-Port Status Strip */}
              <div className="neko-subbox shrink-0 space-y-2 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[13px] font-bold">当前引擎状态</span>
                    {isAdmin && (
                      <span
                        className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                        style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                      >
                        管理员模式
                      </span>
                    )}
                    <span
                      className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                      style={{
                        background: isTurbo ? 'var(--warn-soft)' : 'var(--good-soft)',
                        color: isTurbo ? 'var(--warn)' : 'var(--good)',
                      }}
                    >
                      {isTurbo ? 'Turbo 无限制模式' : '严格沙箱模式'}
                    </span>
                  </div>
                  <span
                    className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-bold"
                    style={{
                      background: engineState.running ? 'var(--good-soft)' : 'var(--warn-soft)',
                      color: engineState.running ? 'var(--good)' : 'var(--warn)',
                    }}
                  >
                    <CheckCircle2 className="h-3 w-3" />
                    {engineState.running ? `运行中 (PID ${engineState.pid})` : '尚未启动'}
                  </span>
                </div>
                <div className="grid grid-cols-2 gap-2.5">
                  <div
                    className="rounded-xl px-3 py-1.5"
                    style={{ background: 'var(--surface)', border: '1px solid var(--line)' }}
                  >
                    <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                      数据面端口（供智能体连接）
                    </div>
                    <code
                      className="mono mt-0.5 block text-[12.5px] font-bold select-text"
                      style={{ color: 'var(--accent)' }}
                    >
                      {localDataUrl}
                    </code>
                  </div>
                  <div
                    className="rounded-xl px-3 py-1.5"
                    style={{ background: 'var(--surface)', border: '1px solid var(--line)' }}
                  >
                    <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                      管理面端口（仅本机隔离）
                    </div>
                    <code
                      className="mono mt-0.5 block text-[12.5px] font-bold select-text"
                      style={{ color: 'var(--good)' }}
                    >
                      {localAdminUrl}
                    </code>
                  </div>
                </div>
              </div>

              {/* 5-Module Live Overview */}
              <div className="grid flex-1 grid-cols-2 gap-2">
                {moduleCards.map((mod, idx) => {
                  const Icon = mod.icon
                  const isWide = idx === moduleCards.length - 1 && moduleCards.length % 2 === 1
                  return (
                    <div
                      key={mod.key}
                      className={`neko-subbox flex flex-col justify-between gap-1 p-2.5 ${isWide ? 'col-span-2' : ''}`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 text-[12.5px] font-bold">
                          <Icon className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                          <span>{mod.name}</span>
                        </div>
                        <span
                          className="rounded-full px-2 py-0.5 text-[10px] font-bold shrink-0"
                          style={{
                            background: mod.enabled ? 'var(--good-soft)' : 'var(--surface)',
                            color: mod.enabled ? 'var(--good)' : 'var(--muted)',
                            border: mod.enabled ? 'none' : '1px solid var(--line)',
                          }}
                        >
                          {mod.enabled ? '已启用' : '未启用'}
                        </span>
                      </div>
                      <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                        {mod.desc}
                      </p>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {step === 1 && (
            <div className="flex h-full flex-col gap-2.5">
              {/* Current Endpoint Banner */}
              <div className="neko-subbox shrink-0 space-y-1.5 p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-bold">当前 MCP 接入地址</span>
                  <span
                    className="rounded-full px-2.5 py-0.5 text-[11px] font-bold"
                    style={{
                      background: publicUrl ? 'var(--good-soft)' : 'var(--surface)',
                      color: publicUrl ? 'var(--good)' : 'var(--muted)',
                      border: publicUrl ? 'none' : '1px solid var(--line)',
                    }}
                  >
                    {publicUrl ? '已配置公网 HTTPS' : '仅本机回环'}
                  </span>
                </div>
                <code
                  className="mono block rounded-lg px-3 py-1.5 text-[12.5px] font-semibold break-all select-text"
                  style={{ background: 'var(--surface)', color: 'var(--accent)' }}
                >
                  {publicUrl ? `${publicUrl}/mcp` : localDataUrl}
                </code>
              </div>

              {/* 2-Column Connection Methods */}
              <div className="grid flex-1 grid-cols-2 gap-2.5">
                <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[13px] font-bold">
                      <Terminal className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                      <span>方式 A · 本机客户端直连</span>
                    </div>
                    <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                      本机运行的 MCP 客户端或本地前端，直接填入{' '}
                      <code className="mono text-[11.5px]">{localDataUrl}</code>（同步兼容{' '}
                      <code className="mono text-[11.5px]">/sse</code>），无需启动任何隧道。
                    </p>
                  </div>
                  <div
                    className="rounded-lg px-2.5 py-1.5 text-[11px]"
                    style={{ background: 'var(--surface)', color: 'var(--muted)' }}
                  >
                    适用：Cursor / Claude Desktop / 本机自建 Agent
                  </div>
                </div>
                <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[13px] font-bold">
                      <Radar className="h-3.5 w-3.5" style={{ color: 'var(--good)' }} />
                      <span>方式 B · 云端智能体公网接入</span>
                    </div>
                    <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                      在「公网隧道」一键启停内置 Cloudflare / FRP，或点击「扫描本机隧道」探测 cpolar /
                      ngrok，也可从近期外部请求中<strong>自动捕获入口并一键回填</strong>。
                    </p>
                  </div>
                  <div
                    className="rounded-lg px-2.5 py-1.5 text-[11px]"
                    style={{ background: 'var(--surface)', color: 'var(--muted)' }}
                  >
                    适用：Gemini / ChatGPT / Claude Web 等云端平台
                  </div>
                </div>
              </div>

              {/* 2-Column Callout Strip */}
              <div className="grid shrink-0 grid-cols-2 gap-2.5">
                <div
                  className="rounded-xl px-3.5 py-2.5 text-[12px] leading-relaxed"
                  style={{
                    background: 'var(--accent-soft)',
                    color: 'var(--ink)',
                    border: '1px solid var(--line)',
                  }}
                >
                  <strong style={{ color: 'var(--accent)' }}>来源 IP 智能归并：</strong>
                  按调用方聚合云端轮换出口 IP，支持展开按 <code className="mono">/24</code>{' '}
                  网段查看，仅对本机 IP 或未认证访问高亮提醒。
                </div>
                <div
                  className="rounded-xl px-3.5 py-2.5 text-[12px] leading-relaxed"
                  style={{
                    background: 'var(--warn-soft)',
                    color: 'var(--warn)',
                    border: '1px solid rgba(217, 119, 6, 0.28)',
                  }}
                >
                  <strong>端口隔离底线：</strong>请仅映射数据面端口 <strong>{port}</strong>
                  ，切勿将隔离管理端口 <strong>{adminPort}</strong> 暴露到公网。
                </div>
              </div>
            </div>
          )}

          {step === 2 && (
            <div className="flex h-full flex-col gap-2.5">
              {/* 2-Column Auth Methods */}
              <div className="grid flex-1 grid-cols-2 gap-2.5">
                <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[13px] font-bold">
                      <KeyRound className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                      <span>OAuth 2.1 自动发现（推荐）</span>
                    </div>
                    <ol
                      className="m-0 list-decimal space-y-1 pl-4 text-[12px] leading-relaxed"
                      style={{ color: 'var(--muted)' }}
                    >
                      <li>
                        在 Web 智能体添加自定义 MCP 并填入公网{' '}
                        <code className="mono text-[11.5px]">/mcp</code> 地址。
                      </li>
                      <li>浏览器自动跳转至 NekoPilot PKCE 授权页。</li>
                      <li>
                        输入总览页的 <strong>6 位动态确认码</strong>（每 60 秒自动刷新且用后即焚）。
                      </li>
                    </ol>
                  </div>
                </div>
                <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[13px] font-bold">
                      <ShieldCheck className="h-3.5 w-3.5" style={{ color: 'var(--good)' }} />
                      <span>Bearer Token + 新设备 2FA</span>
                    </div>
                    <ol
                      className="m-0 list-decimal space-y-1 pl-4 text-[12px] leading-relaxed"
                      style={{ color: 'var(--muted)' }}
                    >
                      <li>
                        在总览页复制主 Token，以{' '}
                        <code className="mono text-[11.5px]">Authorization: Bearer ...</code> 传入。
                      </li>
                      <li>
                        新设备首次接入时桌面端会弹出<strong>本地二次确认框</strong>。
                      </li>
                      <li>核对设备 ID、来源 IP 与应用名后一键放行。</li>
                    </ol>
                  </div>
                </div>
              </div>

              {/* Device ID & Session Linkage Highlight */}
              <div className="neko-subbox shrink-0 flex items-start gap-2.5 p-3">
                <Laptop className="mt-0.5 h-4 w-4 shrink-0" style={{ color: 'var(--accent)' }} />
                <div className="space-y-0.5">
                  <div className="text-[12.5px] font-bold">
                    设备 ID（<code className="mono text-[12px]">dev_xxxxxxxxxxxx</code>）与会话关联
                  </div>
                  <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    同一设备上的不同应用（Google / ChatGPT）或网络 IP 切换无需重复确认；支持设置
                    <strong>自定义备注名</strong>，上方「已授权 OAuth 会话」同步标注所属设备，移除信任即自动吊销关联会话。
                  </p>
                </div>
              </div>

              {/* Secret Isolation Callout */}
              <div
                className="shrink-0 rounded-xl px-3.5 py-2 text-[12px] leading-relaxed"
                style={{
                  background: 'var(--good-soft)',
                  color: 'var(--good)',
                  border: '1px solid rgba(14, 165, 122, 0.28)',
                }}
              >
                <strong>凭据隔离存储：</strong>主 Token、OAuth 确认码与静态 Client Secret 均自动保存在本地{' '}
                <code className="mono text-[11.5px]">.env</code> 中，
                <code className="mono text-[11.5px]">config.yaml</code> 不留明文；总览页支持随时一键轮换。
              </div>
            </div>
          )}

          {step === 3 && (
            <div className="grid h-full grid-cols-2 grid-rows-2 gap-2.5">
              <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[13px] font-bold">
                      <ShieldAlert className="h-4 w-4 shrink-0" style={{ color: 'var(--bad)' }} />
                      <span>全局急停热键</span>
                    </div>
                    <kbd
                      className="mono rounded px-1.5 py-0.5 text-[10.5px] font-bold"
                      style={{
                        background: 'var(--surface)',
                        border: '1px solid var(--line)',
                        color: 'var(--ink)',
                      }}
                    >
                      Ctrl+Alt+Shift+K
                    </kbd>
                  </div>
                  <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    任意时刻按下全局急停热键或点击左下角「一键急停」，将立即熔断全部远端请求并终止正在运行的活动子进程。
                  </p>
                </div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  解除锁定前所有 MCP 调用均返回锁定拒绝。
                </div>
              </div>

              <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-[13px] font-bold">
                      <Zap
                        className="h-4 w-4 shrink-0"
                        style={{ color: isTurbo ? 'var(--warn)' : 'var(--accent)' }}
                      />
                      <span>高危指令拦截</span>
                    </div>
                    <span
                      className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                      style={{
                        background: dangerousBlockOn ? 'var(--good-soft)' : 'var(--bad-soft)',
                        color: dangerousBlockOn ? 'var(--good)' : 'var(--bad)',
                      }}
                    >
                      {dangerousBlockOn ? '已护航' : '已关闭'}
                    </span>
                  </div>
                  <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    默认拦截格式化/根目录强删、引导与注册表凭据篡改、关机、关闭 Defender/防火墙、远程管道脚本、混淆载荷及自身
                    PID 强杀。
                  </p>
                </div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  <strong>Turbo 模式下依然生效</strong>，可在「沙箱策略」增删自定义拦截词。
                </div>
              </div>

              <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                <div className="space-y-1.5">
                  <div className="flex items-center gap-1.5 text-[13px] font-bold">
                    <Activity className="h-4 w-4 shrink-0" style={{ color: 'var(--good)' }} />
                    <span>按天审计与变更回滚</span>
                  </div>
                  <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    工具调用按天归档至{' '}
                    <code className="mono text-[11.5px]">logs/audit-YYYY-MM-DD.jsonl</code>
                    ，支持按日期与模块筛选、查看文件修改 Diff、一键回滚与回收站还原。
                  </p>
                </div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  运行日志自动落盘至 <code className="mono">logs/server.log</code>（5MB 轮转）。
                </div>
              </div>

              <div className="neko-subbox flex flex-col justify-between gap-2 p-3.5">
                <div className="space-y-1.5">
                  <div className="flex items-center gap-1.5 text-[13px] font-bold">
                    <ShieldCheck className="h-4 w-4 shrink-0" style={{ color: 'var(--accent)' }} />
                    <span>后台操控、视觉桥接与提权</span>
                  </div>
                  <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    在「设置」中可配置{' '}
                    <code className="mono text-[11.5px]">Vision Bridge</code>（自动拉取模型、测通与热生效）；操控网页优先{' '}
                    <code className="mono text-[11.5px]">browser_snapshot</code>；常驻应用用{' '}
                    <code className="mono text-[11.5px]">sys_launch_app</code>。
                  </p>
                </div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  管理员模式 + <code className="mono">allow_elevated_launch</code> 可免 UAC 直开提权应用。
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Footer Controls: Contextual Shortcuts on Left + Step Nav on Right */}
        <div
          className="flex flex-wrap items-center justify-between gap-2.5 pt-3"
          style={{ borderTop: '1px solid var(--line)' }}
        >
          <div className="flex flex-wrap items-center gap-2">
            {step === 0 && (
              <>
                <button
                  type="button"
                  onClick={() => jumpTo('dashboard')}
                  className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                >
                  前往总览 <ArrowRight className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => jumpTo('sandbox')}
                  className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                >
                  <Sliders className="h-3.5 w-3.5" /> 配置沙箱策略
                </button>
              </>
            )}
            {step === 1 && (
              <>
                <button
                  type="button"
                  onClick={() => jumpTo('tunnel')}
                  className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                >
                  <Globe className="h-3.5 w-3.5" /> 前往公网隧道
                </button>
                <button
                  type="button"
                  onClick={() => jumpTo('settings')}
                  className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                >
                  前往设置
                </button>
              </>
            )}
            {step === 2 && (
              <button
                type="button"
                onClick={() => jumpTo('dashboard', 'neko-oauth-section')}
                className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
              >
                查看确认码与信任设备 <ArrowRight className="h-3.5 w-3.5" />
              </button>
            )}
            {step === 3 && (
              <>
                <button
                  type="button"
                  onClick={() => jumpTo('audit')}
                  className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                >
                  <Activity className="h-3.5 w-3.5" /> 实时审计
                </button>
                <button
                  type="button"
                  onClick={() => jumpTo('logs')}
                  className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                >
                  <Terminal className="h-3.5 w-3.5" /> 引擎日志
                </button>
              </>
            )}
          </div>

          <div className="flex items-center gap-2">
            <div className="mr-1.5 flex items-center gap-1.5" aria-hidden="true">
              {STEPS.map((s, idx) => (
                <button
                  key={s.key}
                  type="button"
                  onClick={() => setStep(idx)}
                  className="h-1.5 rounded-full transition-all"
                  style={{
                    width: idx === step ? 18 : 6,
                    background: idx === step ? 'var(--accent)' : 'var(--line-strong)',
                    border: 0,
                    padding: 0,
                    cursor: 'pointer',
                  }}
                />
              ))}
            </div>
            {step > 0 && (
              <button
                type="button"
                onClick={() => setStep((s) => Math.max(0, s - 1))}
                className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
              >
                <ChevronLeft className="h-3.5 w-3.5" /> 上一步
              </button>
            )}
            {step < STEPS.length - 1 ? (
              <button
                type="button"
                onClick={() => setStep((s) => Math.min(STEPS.length - 1, s + 1))}
                className="neko-btn neko-btn-primary py-1.5 px-3.5 text-xs"
              >
                下一步 <ChevronRight className="h-3.5 w-3.5" />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => onClose(true)}
                className="neko-btn neko-btn-primary py-1.5 px-3.5 text-xs"
              >
                <CheckCircle2 className="h-3.5 w-3.5" /> 开始使用
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
