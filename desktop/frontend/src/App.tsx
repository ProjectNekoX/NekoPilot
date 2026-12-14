import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  Activity,
  BookOpen,
  CheckCircle2,
  Globe,
  History,
  House,
  Laptop,
  Minus,
  Moon,
  Settings as SettingsIcon,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Square,
  Sun,
  Terminal,
  X,
  XCircle,
  Zap,
} from 'lucide-react'
import type {
  AppConfig,
  AuditEvent,
  DeviceApprovalEvent,
  DeviceTrustState,
  EngineState,
  HealthSnapshot,
  TunnelStatus,
} from './types'
import { backend } from './wailsBridge'
import Dashboard from './pages/Dashboard'
import SandboxConfig from './pages/SandboxConfig'
import AuditLogs from './pages/AuditLogs'
import EngineLogs from './pages/EngineLogs'
import Tunnel from './pages/Tunnel'
import Settings from './pages/Settings'
import UsageGuideModal from './components/UsageGuideModal'
import ChangelogModal from './components/ChangelogModal'
import NekoTooltipLayer from './components/NekoTooltipLayer'

const GUIDE_SEEN_KEY = 'nekopilot_guide_seen_v1'

type TabKey = 'dashboard' | 'sandbox' | 'audit' | 'logs' | 'tunnel' | 'settings'

const TAB_LABELS: Record<TabKey, string> = {
  dashboard: '总览',
  sandbox: '沙箱策略',
  audit: '实时审计',
  logs: '引擎日志',
  tunnel: '公网隧道',
  settings: '设置',
}

export default function App() {
  const [tab, setTab] = useState<TabKey>('dashboard')
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    const saved = window.localStorage.getItem('nekopilot_theme')
    return saved === 'dark' ? 'dark' : 'light'
  })
  const [showGuide, setShowGuide] = useState<boolean>(() => {
    return window.localStorage.getItem(GUIDE_SEEN_KEY) !== '1'
  })
  const [showChangelog, setShowChangelog] = useState(false)
  const [isMaximized, setIsMaximized] = useState(false)
  const [desktopIsAdmin, setDesktopIsAdmin] = useState(false)
  const [config, setConfig] = useState<AppConfig | null>(null)
  const [configPath, setConfigPath] = useState('')
  const [engineState, setEngineState] = useState<EngineState>({
    running: false,
    pid: 0,
    last_error: '',
    python_exe: '',
  })
  const [health, setHealth] = useState<HealthSnapshot | null>(null)
  const [auditEvents, setAuditEvents] = useState<AuditEvent[]>([])
  const [engineLogs, setEngineLogs] = useState<string[]>([])
  const [tunnelStatus, setTunnelStatus] = useState<TunnelStatus>({
    running: false,
    provider: 'none',
    public_url: '',
    last_error: '',
    logs: [],
  })
  const [deviceTrust, setDeviceTrust] = useState<DeviceTrustState>({
    enabled: true,
    approval_timeout_sec: 180,
    pending: [],
    trusted: [],
  })
  const [approvalBusy, setApprovalBusy] = useState(false)
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000))
  const [syncTick, setSyncTick] = useState(0)
  const [anchorTick, setAnchorTick] = useState(0)
  const [toast, setToast] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)
  const lastHealthySyncPidRef = useRef<number>(-1)
  const lastFocusSyncAtRef = useRef<number>(0)
  const scrollAreaRef = useRef<HTMLDivElement | null>(null)
  const pendingAnchorRef = useRef<string | null>(null)

  useEffect(() => {
    const anchorId = pendingAnchorRef.current
    if (!anchorId) return
    let cancelled = false
    let flashTimer: number | null = null
    let retryTimer: number | null = null

    const tryScroll = (attempt: number) => {
      if (cancelled) return
      const container = scrollAreaRef.current
      const el = document.getElementById(anchorId)
      if (!container || !el) {
        if (attempt < 8) {
          retryTimer = window.setTimeout(() => tryScroll(attempt + 1), 40)
        } else {
          pendingAnchorRef.current = null
        }
        return
      }
      pendingAnchorRef.current = null
      const containerRect = container.getBoundingClientRect()
      const elRect = el.getBoundingClientRect()
      const targetTop = Math.max(0, container.scrollTop + (elRect.top - containerRect.top) - 12)
      container.scrollTo({ top: targetTop, behavior: 'smooth' })
      el.classList.remove('neko-anchor-flash')
      void el.offsetWidth
      el.classList.add('neko-anchor-flash')
      flashTimer = window.setTimeout(() => {
        el.classList.remove('neko-anchor-flash')
      }, 1450)
    }

    const rafId = window.requestAnimationFrame(() => tryScroll(0))
    return () => {
      cancelled = true
      window.cancelAnimationFrame(rafId)
      if (retryTimer !== null) window.clearTimeout(retryTimer)
      if (flashTimer !== null) window.clearTimeout(flashTimer)
    }
  }, [tab, anchorTick])

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme)
    window.localStorage.setItem('nekopilot_theme', theme)
    if (backend.isAvailable()) {
      backend.setUITheme(theme).catch(() => {})
    }
  }, [theme])

  useEffect(() => {
    if (engineState.running && backend.isAvailable()) {
      backend.setUITheme(theme).catch(() => {})
    }
  }, [engineState.running, engineState.pid, theme])

  useEffect(() => {
    if (!backend.isAvailable()) return
    const syncMaximized = () => {
      backend
        .windowIsMaximised()
        .then((v) => setIsMaximized(Boolean(v)))
        .catch(() => {})
    }
    syncMaximized()
    window.addEventListener('resize', syncMaximized)
    return () => window.removeEventListener('resize', syncMaximized)
  }, [])

  const notify = (type: 'ok' | 'err', text: string) => {
    setToast({ type, text })
    window.setTimeout(() => setToast(null), 3500)
  }

  const loadDeviceTrust = async () => {
    if (!backend.isAvailable()) return
    try {
      const st = await backend.getDeviceTrustState()
      setDeviceTrust(st)
    } catch {
      // Engine may still be booting
    }
  }

  const syncRuntimeData = async () => {
    if (!backend.isAvailable()) return
    try {
      const [h, evs, devSt] = await Promise.all([
        backend.getHealth(),
        backend.getRecentAudit(200, '', ''),
        backend.getDeviceTrustState(),
      ])
      setHealth(h)
      setAuditEvents(evs.reverse())
      setDeviceTrust(devSt)
      setSyncTick((n) => n + 1)
    } catch {
      // Engine may still be booting
    }
  }

  const refreshAll = async () => {
    if (!backend.isAvailable()) return
    try {
      const [cfg, cfgPath, st, logs, tSt, dSet] = await Promise.all([
        backend.getConfig(),
        backend.getConfigPath(),
        backend.getEngineState(),
        backend.getEngineLogs(),
        backend.getTunnelStatus(),
        backend.getDesktopSettings(),
      ])
      setConfig(cfg)
      setConfigPath(cfgPath)
      setEngineState(st)
      setEngineLogs(logs)
      setTunnelStatus(tSt)
      setDesktopIsAdmin(Boolean(dSet?.is_admin))

      await syncRuntimeData()
    } catch (e) {
      notify('err', String(e))
    }
  }

  useEffect(() => {
    refreshAll()
    const offAudit = backend.onEvent('audit:event', (ev) => {
      const parsed = ev as AuditEvent
      setAuditEvents((prev) => [parsed, ...prev].slice(0, 400))
    })
    const offHealth = backend.onEvent('health:update', (snap) => {
      setHealth(snap as HealthSnapshot)
    })
    const offEngineState = backend.onEvent('engine:state', (st) => {
      setEngineState(st as EngineState)
    })
    const offEngineLog = backend.onEvent('engine:log', (line) => {
      setEngineLogs((prev) => [...prev.slice(-299), String(line)])
    })
    const offTunnel = backend.onEvent('tunnel:status', (st) => {
      setTunnelStatus(st as TunnelStatus)
    })
    const offPanic = backend.onEvent('panic:triggered', (reason) => {
      notify('err', `已触发紧急锁定: ${String(reason)}`)
    })
    const offDeviceApproval = backend.onEvent('device:approval', (raw) => {
      const ev = raw as DeviceApprovalEvent
      if (ev?.action === 'new_pending' && ev.approval) {
        const incoming = ev.approval
        setDeviceTrust((prev) => {
          const exists = prev.pending.some((p) => p.approval_id === incoming.approval_id)
          return exists ? prev : { ...prev, pending: [...prev.pending, incoming] }
        })
      }
      loadDeviceTrust()
    })

    const handleWindowWake = () => {
      if (document.visibilityState === 'hidden') return
      const now = Date.now()
      if (now - lastFocusSyncAtRef.current < 2000) return
      lastFocusSyncAtRef.current = now
      syncRuntimeData()
    }
    window.addEventListener('focus', handleWindowWake)
    document.addEventListener('visibilitychange', handleWindowWake)

    return () => {
      offAudit()
      offHealth()
      offEngineState()
      offEngineLog()
      offTunnel()
      offPanic()
      offDeviceApproval()
      window.removeEventListener('focus', handleWindowWake)
      document.removeEventListener('visibilitychange', handleWindowWake)
    }
  }, [])

  // Auto-sync once as soon as Python Admin API becomes reachable on launch or after engine restart
  const isHealthy = Boolean(health)
  useEffect(() => {
    if (!isHealthy) {
      lastHealthySyncPidRef.current = -1
      return
    }
    const currentPid = engineState.pid || 0
    if (lastHealthySyncPidRef.current === currentPid) return
    lastHealthySyncPidRef.current = currentPid
    syncRuntimeData()
  }, [isHealthy, engineState.pid])

  useEffect(() => {
    if (deviceTrust.pending.length === 0) return
    setNowSec(Math.floor(Date.now() / 1000))
    const timer = window.setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [deviceTrust.pending.length])

  const handleApproveDevice = async (approvalId: string) => {
    setApprovalBusy(true)
    try {
      const next = await backend.approveDevice(approvalId)
      setDeviceTrust(next)
      notify('ok', '已放行该设备并加入信任设备名单')
    } catch (e) {
      notify('err', String(e))
      loadDeviceTrust()
    } finally {
      setApprovalBusy(false)
    }
  }

  const handleDenyDevice = async (approvalId: string) => {
    setApprovalBusy(true)
    try {
      const next = await backend.denyDevice(approvalId)
      setDeviceTrust(next)
      notify('err', '已拒绝该新设备的连接请求')
    } catch (e) {
      notify('err', String(e))
      loadDeviceTrust()
    } finally {
      setApprovalBusy(false)
    }
  }

  const handleRemoveTrustedDevice = async (deviceKey: string) => {
    try {
      const next = await backend.removeTrustedDevice(deviceKey)
      setDeviceTrust(next)
      notify('ok', '已移出信任设备名单并吊销对应会话')
    } catch (e) {
      notify('err', String(e))
    }
  }

  const handleRenameTrustedDevice = async (deviceKey: string, alias: string) => {
    try {
      const next = await backend.renameTrustedDevice(deviceKey, alias)
      setDeviceTrust(next)
      notify('ok', alias.trim() ? `已将设备备注更新为「${alias.trim()}」` : '已清除设备备注名')
    } catch (e) {
      notify('err', String(e))
    }
  }

  const isLocked = Boolean(health?.locked_down)
  const isTurbo = Boolean(health?.turbo_mode ?? config?.server?.turbo_mode)
  const isAdmin = Boolean(desktopIsAdmin || health?.is_admin)

  const handlePanicToggle = async () => {
    try {
      if (isLocked) {
        await backend.resumeFromPanic()
        notify('ok', '已解除急停锁定，沙箱服务恢复运行')
      } else {
        await backend.triggerPanic('Triggered from Desktop Console')
        notify('err', '已进入急停锁定态：所有 MCP 请求与子进程已阻断')
      }
    } catch (e) {
      notify('err', String(e))
    }
  }

  const navItems: { key: TabKey; label: string; icon: typeof House }[] = [
    { key: 'dashboard', label: '总览', icon: House },
    { key: 'sandbox', label: '沙箱策略', icon: Sliders },
    { key: 'audit', label: '实时审计', icon: Activity },
    { key: 'logs', label: '引擎日志', icon: Terminal },
    { key: 'tunnel', label: '公网隧道', icon: Globe },
    { key: 'settings', label: '设置', icon: SettingsIcon },
  ]

  const sidebarStatusClass = isLocked
    ? 'neko-sidebar-status locked'
    : engineState.running
      ? 'neko-sidebar-status connected'
      : 'neko-sidebar-status'

  const sidebarStatusText = isLocked
    ? '急停已锁定'
    : engineState.running
      ? `沙箱运行中 :${config?.server.port ?? 8765}`
      : '引擎已停止'

  return (
    <div className="neko-app-shell">
      {/* Persistent NekoRelay-style Left Sidebar with Masked Character Art */}
      <header className="neko-sidebar">
        <div className="neko-brand">
          <img src="/mark.png" alt="NekoPilot" />
          <div className="neko-brand-lockup">
            <b>NekoPilot</b>
            <span className="neko-brand-word">MCP CONTROL</span>
          </div>
        </div>

        <div className={sidebarStatusClass} aria-live="polite">
          <i aria-hidden="true" />
          <span className="truncate">{sidebarStatusText}</span>
        </div>

        <nav className="neko-rail" aria-label="主导航">
          {navItems.map(({ key, label, icon: Icon }) => (
            <button
              key={key}
              aria-current={tab === key ? 'page' : undefined}
              onClick={() => setTab(key)}
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{label}</span>
              {key === 'audit' && auditEvents.length > 0 && (
                <span
                  className="ml-auto rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                  style={{
                    background:
                      tab === key ? 'rgba(255,255,255,0.24)' : 'var(--accent-soft)',
                    color: tab === key ? '#ffffff' : 'var(--accent)',
                  }}
                >
                  {auditEvents.length}
                </span>
              )}
            </button>
          ))}
        </nav>

        <div className="neko-window-grip" aria-hidden="true" />

        <div className="neko-sidebar-footer">
          <button
            onClick={handlePanicToggle}
            className={`neko-btn w-full text-xs ${
              isLocked ? 'neko-btn-primary' : 'neko-btn-danger'
            }`}
            data-tooltip="全局热键: Ctrl + Alt + Shift + K"
          >
            <ShieldAlert className="h-3.5 w-3.5" />
            {isLocked ? '解除锁定' : '一键急停'}
          </button>
          <button
            type="button"
            onClick={() => setShowChangelog(true)}
            className="neko-sidebar-ver inline-flex w-full items-center justify-center gap-1.5 rounded-lg py-1 transition hover:opacity-100 cursor-pointer"
            style={{ background: 'transparent', border: 'none' }}
            data-tooltip="查看版本更新日志"
          >
            <History className="h-3 w-3 opacity-80" />
            <span>NekoPilot 0.9.2</span>
          </button>
        </div>
      </header>

      {/* Main Workspace Shell */}
      <div className="neko-workspace-shell">
        {/* Frameless 44px Draggable Topbar */}
        <div className="neko-topbar">
          <div className="flex items-center gap-2.5">
            <span className="neko-topbar-crumb">{TAB_LABELS[tab]}</span>
            {isAdmin && !isLocked && (
              <span
                className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold"
                style={{
                  background: 'var(--accent-soft)',
                  color: 'var(--accent)',
                  border: '1px solid var(--line-strong)',
                }}
                data-tooltip-title="Windows 管理员模式"
                data-tooltip={"• 可免 UAC 弹窗静默启动需提权的应用\n• 支持截图并操控管理员权限运行的窗口"}
              >
                <ShieldCheck className="h-3 w-3" />
                管理员模式
              </span>
            )}
            {isTurbo && !isLocked && (
              <span
                className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold"
                style={{
                  background: 'var(--warn-soft)',
                  color: 'var(--warn)',
                  border: '1px solid rgba(217,119,6,0.42)',
                }}
              >
                <Zap className="h-3 w-3" />
                TURBO 无限制模式已开启（高风险）
              </span>
            )}
            {isLocked && (
              <span
                className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold"
                style={{
                  background: 'var(--bad-soft)',
                  color: 'var(--bad)',
                  border: '1px solid rgba(220,53,69,0.34)',
                }}
              >
                <ShieldAlert className="h-3 w-3" />
                急停锁定生效中 (Ctrl+Alt+Shift+K)
              </span>
            )}
          </div>

          <div className="neko-window-tools">
            <button
              type="button"
              onClick={() => setShowGuide(true)}
              data-tooltip="使用引导"
              aria-label="打开使用引导"
            >
              <BookOpen className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
              data-tooltip={theme === 'light' ? '切换为深色星夜模式' : '切换为浅色晴空模式'}
              aria-label="切换明暗主题"
            >
              {theme === 'light' ? (
                <Moon className="h-3.5 w-3.5" />
              ) : (
                <Sun className="h-3.5 w-3.5" />
              )}
            </button>
            <div className="mx-0.5 h-3.5 w-[1px]" style={{ background: 'var(--line)' }} />
            <button
              type="button"
              onClick={() => backend.isAvailable() && backend.windowMinimize()}
              data-tooltip="最小化"
              aria-label="最小化"
            >
              <Minus className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => {
                if (!backend.isAvailable()) return
                backend
                  .windowToggleMaximize()
                  .then((v) => setIsMaximized(Boolean(v)))
                  .catch(() => {})
              }}
              data-tooltip={isMaximized ? '向下还原' : '最大化'}
              aria-label={isMaximized ? '向下还原' : '最大化'}
            >
              {isMaximized ? (
                <svg
                  className="h-3.5 w-3.5"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <rect x="2.5" y="5" width="8.5" height="8.5" rx="1.5" />
                  <path d="M5.5 5V3.5A1.5 1.5 0 0 1 7 2h5.5A1.5 1.5 0 0 1 14 3.5V9a1.5 1.5 0 0 1-1.5 1.5H11" />
                </svg>
              ) : (
                <Square className="h-3 w-3" />
              )}
            </button>
            <button
              type="button"
              className="win-close"
              onClick={() => backend.isAvailable() && backend.windowClose()}
              data-tooltip="关闭窗口"
              aria-label="关闭窗口"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        {/* Scrollable Content Frame */}
        <div ref={scrollAreaRef} className="neko-scroll-area">
          {tab === 'dashboard' && (
            <Dashboard
              config={config}
              configPath={configPath}
              engineState={engineState}
              health={health}
              tunnelStatus={tunnelStatus}
              deviceTrust={deviceTrust}
              syncTick={syncTick}
              onRefresh={refreshAll}
              onReloadDeviceTrust={loadDeviceTrust}
              onRemoveTrustedDevice={handleRemoveTrustedDevice}
              onRenameTrustedDevice={handleRenameTrustedDevice}
              onNotify={notify}
              onPanicToggle={handlePanicToggle}
            />
          )}
          {tab === 'sandbox' && config && (
            <SandboxConfig
              config={config}
              onSave={async (updated) => {
                await backend.saveConfigAndRestart(updated)
                setConfig(updated)
                notify('ok', '沙箱配置已保存并自动重启 MCP 引擎生效')
                window.setTimeout(refreshAll, 1200)
              }}
              onNotify={notify}
            />
          )}
          {tab === 'audit' && (
            <AuditLogs
              events={auditEvents}
              config={config}
              onReload={refreshAll}
              onNotify={notify}
            />
          )}
          {tab === 'logs' && (
            <EngineLogs
              engineState={engineState}
              engineLogs={engineLogs}
              onRefresh={refreshAll}
              onClearLogs={() => setEngineLogs([])}
              onNotify={notify}
            />
          )}
          {tab === 'tunnel' && config && (
            <Tunnel
              config={config}
              health={health}
              tunnelStatus={tunnelStatus}
              onSaveConfig={async (updated) => {
                await backend.saveConfigAndRestart(updated)
                setConfig(updated)
                notify('ok', '隧道配置已保存')
              }}
              onNotify={notify}
            />
          )}
          {tab === 'settings' && (
            <Settings
              theme={theme}
              onChangeTheme={setTheme}
              onRefresh={refreshAll}
              onNotify={notify}
            />
          )}
        </div>
      </div>

      {deviceTrust.pending.length > 0 &&
        createPortal(
          (() => {
            const req = deviceTrust.pending[0]
            const remain = Math.max(0, Math.floor(req.expires_at - nowSec))
            return (
              <div
                className="fixed z-50 flex items-center justify-center p-4"
                style={{
                  top: 0,
                  right: 0,
                  bottom: 0,
                  left: 'var(--rail)',
                  margin: 0,
                  background: 'rgba(12, 10, 32, 0.58)',
                  backdropFilter: 'blur(7px)',
                }}
              >
                <div
                  className="neko-card w-full max-w-lg space-y-4 p-6"
                  style={{
                    background: 'var(--surface-strong)',
                    borderColor: 'var(--line-strong)',
                    boxShadow: 'var(--shadow-lg)',
                  }}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-start gap-3">
                      <div
                        className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl"
                        style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                      >
                        <ShieldCheck className="h-5 w-5" />
                      </div>
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="m-0 text-base font-extrabold">
                            新设备连接二次确认
                          </h3>
                          <span
                            className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                          >
                            {req.auth_type === 'oauth' ? 'OAuth 2.1 网页已通过' : 'Bearer Token 首次接入'}
                          </span>
                          {deviceTrust.pending.length > 1 && (
                            <span
                              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                              style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                            >
                              共 {deviceTrust.pending.length} 条待确认
                            </span>
                          )}
                        </div>
                        <p className="m-0 mt-1 text-xs" style={{ color: 'var(--muted)' }}>
                          检测到一台未在信任名单中的新设备正在连接本机 NekoPilot，请核对来源后确认是否放行。
                        </p>
                      </div>
                    </div>
                    <span
                      className="mono shrink-0 rounded-full px-2.5 py-1 text-xs font-bold"
                      style={{
                        background: remain <= 20 ? 'var(--bad-soft)' : 'var(--surface-soft)',
                        color: remain <= 20 ? 'var(--bad)' : 'var(--accent)',
                      }}
                    >
                      {remain}s
                    </span>
                  </div>

                  <div className="neko-subbox space-y-2 p-3.5 text-xs">
                    <div className="flex items-center justify-between gap-3">
                      <span style={{ color: 'var(--muted)' }}>设备 ID</span>
                      <code
                        className="mono rounded-md px-2 py-0.5 font-extrabold select-text"
                        style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                      >
                        {req.machine_id || req.device_key}
                      </code>
                    </div>
                    <div className="flex items-center justify-between gap-3">
                      <span style={{ color: 'var(--muted)' }}>设备环境</span>
                      <span className="flex items-center gap-1.5 font-bold">
                        <Laptop className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                        {req.user_agent || req.label}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-3">
                      <span style={{ color: 'var(--muted)' }}>请求应用</span>
                      <span className="font-bold">{req.client_name}</span>
                    </div>
                    <div className="flex items-center justify-between gap-3">
                      <span style={{ color: 'var(--muted)' }}>来源 IP</span>
                      <code className="mono font-bold" style={{ color: 'var(--accent)' }}>
                        {req.remote_ip}
                      </code>
                    </div>
                    {req.redirect_uri && (
                      <div className="flex items-start justify-between gap-3">
                        <span className="shrink-0" style={{ color: 'var(--muted)' }}>
                          回调地址
                        </span>
                        <code
                          className="mono text-right text-[11px] break-all"
                          style={{ color: 'var(--muted)' }}
                        >
                          {req.redirect_uri}
                        </code>
                      </div>
                    )}
                    {req.requested_modules.length > 0 && (
                      <div className="flex items-center justify-between gap-3 pt-1">
                        <span className="shrink-0" style={{ color: 'var(--muted)' }}>
                          申请权限模块
                        </span>
                        <div className="flex flex-wrap justify-end gap-1">
                          {req.requested_modules.map((m) => (
                            <span
                              key={m}
                              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                            >
                              {m}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>

                  <div
                    className="rounded-xl px-3.5 py-2.5 text-xs leading-relaxed"
                    style={{
                      background: 'var(--good-soft)',
                      color: 'var(--good)',
                      border: '1px solid rgba(14, 165, 122, 0.28)',
                    }}
                  >
                    点击「允许并加入信任名单」后，该设备将持久化保存到本机信任列表，后续再次连接无需重复确认；你随时可在总览页一键移除信任。
                  </div>

                  <div className="flex items-center justify-end gap-2.5 pt-1">
                    <button
                      disabled={approvalBusy}
                      onClick={() => handleDenyDevice(req.approval_id)}
                      className="neko-btn neko-btn-soft"
                      style={{ color: 'var(--bad)' }}
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      拒绝连接
                    </button>
                    <button
                      disabled={approvalBusy}
                      onClick={() => handleApproveDevice(req.approval_id)}
                      className="neko-btn neko-btn-primary"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      {approvalBusy ? '处理中...' : '允许并加入信任名单'}
                    </button>
                  </div>
                </div>
              </div>
            )
          })(),
          document.body,
        )}

      {showGuide &&
        deviceTrust.pending.length === 0 &&
        createPortal(
          <UsageGuideModal
            open={showGuide}
            config={config}
            engineState={engineState}
            health={health}
            tunnelStatus={tunnelStatus}
            onClose={(markSeen = true) => {
              if (markSeen) {
                window.localStorage.setItem(GUIDE_SEEN_KEY, '1')
              }
              setShowGuide(false)
            }}
            onNavigate={(target, anchorId) => {
              pendingAnchorRef.current = anchorId ?? null
              setTab(target)
              setAnchorTick((n) => n + 1)
            }}
          />,
          document.body,
        )}

      {showChangelog &&
        deviceTrust.pending.length === 0 &&
        createPortal(
          <ChangelogModal open={showChangelog} onClose={() => setShowChangelog(false)} />,
          document.body,
        )}

      {toast && (
        <div className="neko-toast" role="status">
          <span
            className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-xs font-extrabold"
            style={{
              background: toast.type === 'ok' ? 'var(--good-soft)' : 'var(--bad-soft)',
              color: toast.type === 'ok' ? 'var(--good)' : 'var(--bad)',
            }}
          >
            {toast.type === 'ok' ? '✓' : '!'}
          </span>
          <span>{toast.text}</span>
        </div>
      )}

      <NekoTooltipLayer />
    </div>
  )
}
