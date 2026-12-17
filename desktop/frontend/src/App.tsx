import { Suspense, lazy, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BellRing,
  BookOpen,
  CheckCircle2,
  Compass,
  Cpu,
  Download,
  Globe,
  History,
  House,
  Laptop,
  ListChecks,
  Loader2,
  Minus,
  Moon,
  Palette,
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
  BootstrapState,
  DeviceApprovalEvent,
  DeviceTrustState,
  EngineState,
  HealthSnapshot,
  RuntimeEnvStatus,
  ThemePalette,
  TunnelStatus,
  UpdateState,
} from './types'
import { backend } from './wailsBridge'
import {
  type AlertSeverity,
  classifyEngineLogAnomaly,
  classifyTunnelLogAnomaly,
} from './utils/logAlerts'
import Dashboard from './pages/Dashboard'
import NekoTooltipLayer from './components/NekoTooltipLayer'

const SandboxConfig = lazy(() => import('./pages/SandboxConfig'))
const Tasks = lazy(() => import('./pages/Tasks'))
const AuditLogs = lazy(() => import('./pages/AuditLogs'))
const EngineLogs = lazy(() => import('./pages/EngineLogs'))
const Tunnel = lazy(() => import('./pages/Tunnel'))
const Settings = lazy(() => import('./pages/Settings'))
const UsageGuideModal = lazy(() => import('./components/UsageGuideModal'))
const InteractiveTour = lazy(() => import('./components/InteractiveTour'))
const ChangelogModal = lazy(() => import('./components/ChangelogModal'))
const EnvBootstrapModal = lazy(() => import('./components/EnvBootstrapModal'))

const GUIDE_SEEN_KEY = 'nekopilot_guide_seen_v1'

type TabKey = 'dashboard' | 'sandbox' | 'tasks' | 'audit' | 'logs' | 'tunnel' | 'settings'
type AlertTabKey = 'audit' | 'logs' | 'tunnel'

interface ToastMessage {
  type: 'ok' | 'warn' | 'err'
  text: string
  actionLabel?: string
  onAction?: () => void
}

interface UnreadAlertBucket {
  count: number
  severity: AlertSeverity
  lastText: string
  updatedAt: number
}

const EMPTY_ALERTS: Record<AlertTabKey, UnreadAlertBucket> = {
  audit: { count: 0, severity: 'warn', lastText: '', updatedAt: 0 },
  logs: { count: 0, severity: 'warn', lastText: '', updatedAt: 0 },
  tunnel: { count: 0, severity: 'warn', lastText: '', updatedAt: 0 },
}

const TAB_LABELS: Record<TabKey, string> = {
  dashboard: '总览',
  sandbox: '沙箱策略',
  tasks: '任务中心',
  audit: '实时审计',
  logs: '引擎日志',
  tunnel: '公网隧道',
  settings: '设置',
}

const ALERT_ACTION_LABELS: Record<AlertTabKey, string> = {
  audit: '查看审计',
  logs: '查看日志',
  tunnel: '查看隧道',
}

export default function App() {
  const [tab, setTab] = useState<TabKey>('dashboard')
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    const saved = window.localStorage.getItem('nekopilot_theme')
    return saved === 'dark' ? 'dark' : 'light'
  })
  const [palette, setPalette] = useState<ThemePalette>(() => {
    const saved = window.localStorage.getItem('nekopilot_palette')
    return saved === 'azure' ? 'azure' : 'sakura'
  })
  const [showGuide, setShowGuide] = useState<boolean>(() => {
    return window.localStorage.getItem(GUIDE_SEEN_KEY) !== '1'
  })
  const [showTour, setShowTour] = useState(false)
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
  const [todayAuditTotal, setTodayAuditTotal] = useState<number>(0)
  const [waitingTaskCount, setWaitingTaskCount] = useState<number>(0)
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
  const [updateState, setUpdateState] = useState<UpdateState | null>(null)
  const [runtimeEnv, setRuntimeEnv] = useState<RuntimeEnvStatus | null>(null)
  const [bootstrapState, setBootstrapState] = useState<BootstrapState | null>(null)
  const [showBootstrapModal, setShowBootstrapModal] = useState(false)
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000))
  const [syncTick, setSyncTick] = useState(0)
  const [anchorTick, setAnchorTick] = useState(0)
  const [toast, setToast] = useState<ToastMessage | null>(null)
  const [unreadAlerts, setUnreadAlerts] =
    useState<Record<AlertTabKey, UnreadAlertBucket>>(EMPTY_ALERTS)
  const tabRef = useRef<TabKey>(tab)
  const toastTimerRef = useRef<number | null>(null)
  const notifiedUpdateKeyRef = useRef<string>('')
  const autoPromptedBootstrapRef = useRef(false)
  const lastAlertToastRef = useRef<Record<AlertTabKey, { at: number; severity: AlertSeverity }>>({
    audit: { at: 0, severity: 'warn' },
    logs: { at: 0, severity: 'warn' },
    tunnel: { at: 0, severity: 'warn' },
  })
  const tunnelBaselineReadyRef = useRef(false)
  const prevTunnelLastLineRef = useRef('')
  const prevTunnelLastErrRef = useRef('')
  const prevEngineLastErrRef = useRef('')
  const lastHealthySyncPidRef = useRef<number>(-1)
  const lastFocusSyncAtRef = useRef<number>(0)
  const scrollAreaRef = useRef<HTMLDivElement | null>(null)
  const pendingAnchorRef = useRef<string | null>(null)

  useEffect(() => {
    tabRef.current = tab
    if (!pendingAnchorRef.current && scrollAreaRef.current) {
      scrollAreaRef.current.scrollTop = 0
    }
    if (tab === 'audit' || tab === 'logs' || tab === 'tunnel') {
      setUnreadAlerts((prev) =>
        prev[tab].count === 0
          ? prev
          : {
              ...prev,
              [tab]: { count: 0, severity: 'warn', lastText: '', updatedAt: 0 },
            },
      )
    }
  }, [tab])

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current)
      }
    }
  }, [])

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
    document.documentElement.setAttribute('data-palette', palette)
    window.localStorage.setItem('nekopilot_palette', palette)
  }, [palette])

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

  const showToast = (msg: ToastMessage, durationMs = 3800) => {
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current)
      toastTimerRef.current = null
    }
    setToast(msg)
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null)
      toastTimerRef.current = null
    }, durationMs)
  }

  const notify = (type: 'ok' | 'err', text: string) => {
    showToast({ type, text }, type === 'err' ? 4500 : 3500)
  }

  const openUpdatePanel = () => {
    setShowChangelog(false)
    setShowGuide(false)
    pendingAnchorRef.current = 'tour-settings-updates'
    setTab('settings')
    setAnchorTick((n) => n + 1)
  }

  const handleQuickCheckUpdate = async () => {
    if (!backend.isAvailable()) return
    try {
      const st = await backend.checkForUpdates(true)
      setUpdateState(st)
      if (st.status === 'error') {
        notify('err', st.error || '检查更新失败')
      } else if (st.has_update) {
        showToast(
          {
            type: 'ok',
            text: `发现新版本 v${st.latest_version}`,
            actionLabel: '查看更新',
            onAction: openUpdatePanel,
          },
          6000,
        )
      } else {
        notify('ok', `当前 v${st.current_version} 已是最新版本`)
      }
    } catch (e) {
      notify('err', `检查更新失败：${String(e)}`)
    }
  }

  const jumpToTab = (target: TabKey) => {
    setTab(target)
    if (target === 'audit' || target === 'logs' || target === 'tunnel') {
      setUnreadAlerts((prev) =>
        prev[target].count === 0
          ? prev
          : {
              ...prev,
              [target]: { count: 0, severity: 'warn', lastText: '', updatedAt: 0 },
            },
      )
    }
  }

  const recordAnomaly = (source: AlertTabKey, severity: AlertSeverity, summary: string) => {
    const now = Date.now()
    const isViewing = tabRef.current === source
    if (!isViewing) {
      setUnreadAlerts((prev) => {
        const cur = prev[source]
        return {
          ...prev,
          [source]: {
            count: Math.min(99, cur.count + 1),
            severity: cur.count > 0 && cur.severity === 'err' ? 'err' : severity,
            lastText: summary,
            updatedAt: now,
          },
        }
      })
    }

    const last = lastAlertToastRef.current[source]
    const escalated = severity === 'err' && last.severity !== 'err'
    if (!isViewing || severity === 'err') {
      if (now - last.at >= 3200 || escalated) {
        lastAlertToastRef.current[source] = { at: now, severity }
        showToast(
          {
            type: severity,
            text: summary,
            actionLabel: isViewing ? undefined : ALERT_ACTION_LABELS[source],
            onAction: isViewing
              ? undefined
              : () => {
                  jumpToTab(source)
                  setToast(null)
                },
          },
          severity === 'err' ? 5600 : 4400,
        )
      }
    }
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
      const [h, evs, devSt, auditDatesRes] = await Promise.all([
        backend.getHealth(),
        backend.getRecentAudit(500, '', ''),
        backend.getDeviceTrustState(),
        backend.getAuditDates().catch(() => null),
      ])
      setHealth(h)
      const reversedEvs = [...evs].reverse()
      setAuditEvents(reversedEvs)
      const todayEntry = auditDatesRes?.dates?.find((d) => d.is_today)
      const realTodayCount = todayEntry?.count ?? 0
      setTodayAuditTotal(Math.max(realTodayCount, reversedEvs.length))
      setDeviceTrust(devSt)
      setSyncTick((n) => n + 1)
    } catch {
      // Engine may still be booting
    }
  }

  const refreshRuntimeEnv = async (autoOpenIfNotReady = false) => {
    if (!backend.isAvailable()) return
    try {
      const env = await backend.getRuntimeEnvStatus()
      setRuntimeEnv(env)
      if (autoOpenIfNotReady && !env.ready && !autoPromptedBootstrapRef.current) {
        autoPromptedBootstrapRef.current = true
        setShowBootstrapModal(true)
      }
    } catch {
      // Ignore probe error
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
      prevEngineLastErrRef.current = st.last_error || ''
      setEngineLogs(logs)
      setTunnelStatus(tSt)
      tunnelBaselineReadyRef.current = true
      prevTunnelLastLineRef.current = tSt.logs.length > 0 ? tSt.logs[tSt.logs.length - 1] : ''
      prevTunnelLastErrRef.current = tSt.last_error || ''
      setDesktopIsAdmin(Boolean(dSet?.is_admin))
      backend
        .getUpdateState()
        .then(setUpdateState)
        .catch(() => {})
      void refreshRuntimeEnv(true)

      await syncRuntimeData()
    } catch (e) {
      notify('err', String(e))
    }
  }

  useEffect(() => {
    refreshAll()
    const offAudit = backend.onEvent('audit:event', (ev) => {
      const parsed = ev as AuditEvent
      setAuditEvents((prev) => [parsed, ...prev].slice(0, 1000))
      setTodayAuditTotal((n) => n + 1)
      if (parsed.status === 'DEVICE_PENDING_APPROVAL') {
        return
      }
      if (
        parsed.decision === 'ERROR' ||
        parsed.decision === 'DENY' ||
        (parsed.status && parsed.status !== 'OK' && parsed.decision !== 'ALLOW')
      ) {
        const sev: AlertSeverity = parsed.decision === 'ERROR' ? 'err' : 'warn'
        const targetLabel = `${parsed.module}.${parsed.tool}`
        const summary =
          sev === 'err'
            ? `工具执行异常：${targetLabel}${parsed.status ? ` (${parsed.status})` : ''}`
            : `审计拦截：${targetLabel}${parsed.status ? ` (${parsed.status})` : ''}`
        recordAnomaly('audit', sev, summary)
      }
    })
    const offHealth = backend.onEvent('health:update', (snap) => {
      setHealth(snap as HealthSnapshot)
    })
    const offEngineState = backend.onEvent('engine:state', (st) => {
      const next = st as EngineState
      setEngineState(next)
      const nextErr = (next.last_error || '').trim()
      if (nextErr && nextErr !== prevEngineLastErrRef.current) {
        recordAnomaly('logs', 'err', `引擎异常：${nextErr}`)
      }
      prevEngineLastErrRef.current = nextErr
    })
    const offEngineLog = backend.onEvent('engine:log', (line) => {
      const text = String(line)
      setEngineLogs((prev) => [...prev.slice(-299), text])
      const anomaly = classifyEngineLogAnomaly(text)
      if (anomaly && !anomaly.isStartupNotice) {
        recordAnomaly('logs', anomaly.severity, anomaly.summary)
      }
    })
    const offTunnel = backend.onEvent('tunnel:status', (st) => {
      const next = st as TunnelStatus
      setTunnelStatus(next)

      const nextLogs = next.logs ?? []
      const nextErr = (next.last_error || '').trim()

      if (!tunnelBaselineReadyRef.current) {
        tunnelBaselineReadyRef.current = true
        prevTunnelLastLineRef.current = nextLogs.length > 0 ? nextLogs[nextLogs.length - 1] : ''
        prevTunnelLastErrRef.current = nextErr
        return
      }

      if (nextErr && nextErr !== prevTunnelLastErrRef.current) {
        recordAnomaly('tunnel', 'err', `隧道异常：${nextErr}`)
      }
      prevTunnelLastErrRef.current = nextErr

      if (nextLogs.length === 0) {
        prevTunnelLastLineRef.current = ''
        return
      }

      let newLines: string[] = []
      const prevTail = prevTunnelLastLineRef.current
      if (!prevTail) {
        newLines = nextLogs.slice(-3)
      } else {
        const idx = nextLogs.lastIndexOf(prevTail)
        if (idx >= 0) {
          newLines = nextLogs.slice(idx + 1)
        } else {
          newLines = nextLogs.slice(-2)
        }
      }
      prevTunnelLastLineRef.current = nextLogs[nextLogs.length - 1]

      let worst: { severity: AlertSeverity; summary: string } | null = null
      for (const l of newLines) {
        const anomaly = classifyTunnelLogAnomaly(l)
        if (!anomaly) continue
        if (!worst || (anomaly.severity === 'err' && worst.severity !== 'err')) {
          worst = { severity: anomaly.severity, summary: anomaly.summary }
        } else if (anomaly.severity === worst.severity) {
          worst = { severity: anomaly.severity, summary: anomaly.summary }
        }
      }
      if (worst) {
        recordAnomaly('tunnel', worst.severity, worst.summary)
      }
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
    const offUpdaterStatus = backend.onEvent('updater:status', (raw) => {
      const next = raw as UpdateState
      setUpdateState(next)
      if (
        next?.has_update &&
        !next.is_ignored &&
        (next.status === 'available' || next.status === 'ready')
      ) {
        const key = `${next.latest_version}:${next.status}`
        if (notifiedUpdateKeyRef.current !== key) {
          notifiedUpdateKeyRef.current = key
          showToast(
            {
              type: 'ok',
              text:
                next.status === 'ready'
                  ? `新版本 v${next.latest_version} 已下载校验就绪，可一键安装重启`
                  : `发现 NekoPilot 新版本 v${next.latest_version}`,
              actionLabel: '前往更新',
              onAction: openUpdatePanel,
            },
            6500,
          )
        }
      }
    })
    const offUpdaterOpen = backend.onEvent('updater:open', () => {
      openUpdatePanel()
    })
    const offBootstrapStatus = backend.onEvent('bootstrap:status', (raw) => {
      const next = raw as BootstrapState
      setBootstrapState(next)
      if (next?.env?.checked_at) {
        setRuntimeEnv(next.env)
      }
      if (next?.status === 'done' && next.env?.ready) {
        window.setTimeout(() => void refreshAll(), 1200)
      }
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
      offUpdaterStatus()
      offUpdaterOpen()
      offBootstrapStatus()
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

  // Poll waiting automation tasks lightly so the sidebar badge alerts on irreversible confirmations
  useEffect(() => {
    if (!isHealthy || !backend.isAvailable()) {
      setWaitingTaskCount(0)
      return
    }
    const pollWaiting = () => {
      backend
        .getAutomationTasks('WAITING', 20)
        .then((res) => setWaitingTaskCount(res?.count ?? res?.tasks?.length ?? 0))
        .catch(() => {})
    }
    pollWaiting()
    const timer = window.setInterval(pollWaiting, 5000)
    return () => window.clearInterval(timer)
  }, [isHealthy])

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
    { key: 'tasks', label: '任务中心', icon: ListChecks },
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

  const alertBuckets: { key: AlertTabKey; bucket: UnreadAlertBucket }[] = [
    { key: 'audit', bucket: unreadAlerts.audit },
    { key: 'logs', bucket: unreadAlerts.logs },
    { key: 'tunnel', bucket: unreadAlerts.tunnel },
  ]
  const totalUnreadAlerts = alertBuckets.reduce((sum, x) => sum + x.bucket.count, 0)
  const topAlertEntry = alertBuckets
    .filter((x) => x.bucket.count > 0)
    .sort((a, b) => {
      if (a.bucket.severity !== b.bucket.severity) {
        return a.bucket.severity === 'err' ? -1 : 1
      }
      return b.bucket.updatedAt - a.bucket.updatedAt
    })[0]
  const topAlertSeverity: AlertSeverity = topAlertEntry?.bucket.severity ?? 'warn'

  return (
    <div className="neko-app-shell">
      {/* Persistent NekoRelay-style Left Sidebar with Masked Character Art */}
      <header className="neko-sidebar">
        <div className="neko-brand">
          <img src={palette === 'azure' ? '/azure-mark.png' : '/mark.png'} alt="NekoPilot" />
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
          {navItems.map(({ key, label, icon: Icon }) => {
            const alertBucket =
              key === 'audit' || key === 'logs' || key === 'tunnel' ? unreadAlerts[key] : null
            const hasAlert = Boolean(alertBucket && alertBucket.count > 0)
            return (
              <button
                key={key}
                aria-current={tab === key ? 'page' : undefined}
                onClick={() => jumpToTab(key)}
                data-tooltip={
                  hasAlert && alertBucket?.lastText
                    ? `未读异常 (${alertBucket.count})：${alertBucket.lastText}`
                    : key === 'tasks' && waitingTaskCount > 0
                      ? `${waitingTaskCount} 个自动化任务等待人工确认不可逆步骤`
                      : key === 'audit' && todayAuditTotal > 0
                      ? `今日审计总计 ${todayAuditTotal} 条${todayAuditTotal > auditEvents.length ? `（列表展示最近 ${auditEvents.length} 条）` : ''}`
                      : undefined
                }
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span>{label}</span>
                {hasAlert && alertBucket ? (
                  <span
                    className={`neko-nav-badge ${
                      tab === key
                        ? 'is-active'
                        : alertBucket.severity === 'err'
                          ? 'is-err is-pulse'
                          : 'is-warn is-pulse'
                    }`}
                  >
                    <span className="neko-nav-badge-dot" aria-hidden="true" />
                    {alertBucket.count >= 99 ? '99+' : alertBucket.count}
                  </span>
                ) : key === 'tasks' && waitingTaskCount > 0 ? (
                  <span
                    className={`neko-nav-badge ${
                      tab === key ? 'is-active' : 'is-warn is-pulse'
                    }`}
                  >
                    <span className="neko-nav-badge-dot" aria-hidden="true" />
                    {waitingTaskCount >= 99 ? '99+' : waitingTaskCount}
                  </span>
                ) : (
                  key === 'audit' &&
                  Math.max(todayAuditTotal, auditEvents.length) > 0 && (
                    <span
                      className="ml-auto rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                      style={{
                        background:
                          tab === key ? 'rgba(255,255,255,0.24)' : 'var(--accent-soft)',
                        color: tab === key ? '#ffffff' : 'var(--accent)',
                      }}
                    >
                      {(() => {
                        const total = Math.max(todayAuditTotal, auditEvents.length)
                        return total > 999 ? '999+' : total
                      })()}
                    </span>
                  )
                )}
              </button>
            )
          })}
        </nav>

        <div className="neko-window-grip" aria-hidden="true" />

        <div id="tour-sidebar-panic" className="neko-sidebar-footer">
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
            data-tooltip={
              updateState?.has_update && !updateState.is_ignored
                ? `发现新版本 v${updateState.latest_version}，点击查看更新日志或升级`
                : '查看版本更新日志'
            }
          >
            <History className="h-3 w-3 opacity-80" />
            <span>NekoPilot {updateState?.current_version || '0.9.5'}</span>
            {updateState?.has_update && !updateState.is_ignored && (
              <span
                className="h-2 w-2 rounded-full"
                style={{
                  background: updateState.status === 'ready' ? 'var(--good)' : 'var(--accent)',
                  boxShadow: '0 0 0 2px var(--surface-strong)',
                }}
              />
            )}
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
            {runtimeEnv && !runtimeEnv.ready && (
              <button
                type="button"
                onClick={() => setShowBootstrapModal(true)}
                className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold transition hover:opacity-90"
                style={{
                  background: 'var(--warn-soft)',
                  color: 'var(--warn)',
                  border: '1px solid rgba(217,119,6,0.42)',
                  cursor: 'pointer',
                  // @ts-expect-error Wails custom CSS property
                  '--wails-draggable': 'no-drag',
                }}
                data-tooltip={runtimeEnv.summary || '点击一键初始化本地 Python 引擎环境'}
              >
                <Cpu className="h-3 w-3" />
                {bootstrapState?.status === 'running'
                  ? '正在初始化引擎环境...'
                  : '引擎环境未就绪 · 一键初始化'}
              </button>
            )}
            {updateState?.has_update && !updateState.is_ignored && (
              <button
                type="button"
                onClick={openUpdatePanel}
                className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold transition hover:opacity-90"
                style={{
                  background:
                    updateState.status === 'ready' ? 'var(--good-soft)' : 'var(--accent-soft)',
                  color: updateState.status === 'ready' ? 'var(--good)' : 'var(--accent)',
                  border:
                    updateState.status === 'ready'
                      ? '1px solid rgba(14,165,122,0.34)'
                      : '1px solid var(--line-strong)',
                  cursor: 'pointer',
                  // @ts-expect-error Wails custom CSS property
                  '--wails-draggable': 'no-drag',
                }}
                data-tooltip="点击前往「设置 → 软件更新与自动升级」查看详情或立即安装"
              >
                <Download className="h-3 w-3" />
                {updateState.status === 'ready'
                  ? `v${updateState.latest_version} 已就绪 · 安装重启`
                  : `发现新版本 v${updateState.latest_version}`}
              </button>
            )}
          </div>

          <div className="neko-window-tools">
            {totalUnreadAlerts > 0 && topAlertEntry && (
              <button
                type="button"
                onClick={() => jumpToTab(topAlertEntry.key)}
                className={`neko-topbar-alert ${
                  topAlertSeverity === 'err' ? 'is-err' : 'is-warn'
                }`}
                data-tooltip-title={`未读异常 (${totalUnreadAlerts})`}
                data-tooltip={`${topAlertEntry.bucket.lastText}\n点击立即前往「${TAB_LABELS[topAlertEntry.key]}」`}
              >
                <BellRing className="h-3.5 w-3.5 shrink-0" />
                <span>异常 {totalUnreadAlerts >= 99 ? '99+' : totalUnreadAlerts}</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                setShowGuide(false)
                setShowChangelog(false)
                setShowTour(true)
              }}
              data-tooltip="操作引导"
              aria-label="操作引导"
            >
              <Compass className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setShowGuide(true)}
              data-tooltip="快速使用文档"
              aria-label="打开使用引导"
            >
              <BookOpen className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setPalette((p) => (p === 'sakura' ? 'azure' : 'sakura'))}
              data-tooltip={palette === 'sakura' ? '切换为海盐天青配色' : '切换为樱花暮玫配色'}
              aria-label="切换配色方案"
            >
              <Palette className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
              data-tooltip={
                theme === 'light'
                  ? palette === 'azure'
                    ? '切换为深色星海夜'
                    : '切换为深色暮玫夜'
                  : palette === 'azure'
                    ? '切换为浅色海盐青'
                    : '切换为浅色樱花粉'
              }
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
          {tab !== 'dashboard' && (
            <Suspense
              fallback={
                <div className="neko-card relative overflow-hidden p-6">
                  <div className="neko-loading-bar" />
                  <div
                    className="flex items-center gap-2 text-xs font-semibold"
                    style={{ color: 'var(--accent)' }}
                  >
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    <span>正在加载页面...</span>
                  </div>
                </div>
              }
            >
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
              {tab === 'tasks' && (
                <Tasks
                  onNotify={notify}
                  onWaitingCountChange={setWaitingTaskCount}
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
                  palette={palette}
                  updateState={updateState}
                  onUpdateStateChange={setUpdateState}
                  onChangeTheme={setTheme}
                  onChangePalette={setPalette}
                  onRefresh={refreshAll}
                  onNotify={notify}
                />
              )}
            </Suspense>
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

      <Suspense fallback={null}>
        {showBootstrapModal &&
          deviceTrust.pending.length === 0 &&
          createPortal(
            <EnvBootstrapModal
              open={showBootstrapModal}
              envStatus={runtimeEnv}
              bootstrapState={bootstrapState}
              onRefreshEnv={() => refreshRuntimeEnv(false)}
              onBootstrapStateChange={(st) => {
                setBootstrapState(st)
                if (st?.env?.checked_at) {
                  setRuntimeEnv(st.env)
                }
              }}
              onNotify={notify}
              onClose={() => setShowBootstrapModal(false)}
            />,
            document.body,
          )}

        {showGuide &&
          !showBootstrapModal &&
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
              onStartTour={() => {
                window.localStorage.setItem(GUIDE_SEEN_KEY, '1')
                setShowGuide(false)
                setShowTour(true)
              }}
            />,
            document.body,
          )}

        {showTour && deviceTrust.pending.length === 0 && (
          <InteractiveTour
            open={showTour && deviceTrust.pending.length === 0}
            currentTab={tab}
            onSelectTab={(target) => jumpToTab(target)}
            onClose={(completed) => {
              setShowTour(false)
              window.localStorage.setItem(GUIDE_SEEN_KEY, '1')
              if (completed) {
                jumpToTab('dashboard')
                window.requestAnimationFrame(() => {
                  scrollAreaRef.current?.scrollTo({ top: 0, behavior: 'smooth' })
                })
                notify('ok', '已完成操作引导，已返回总览页')
              }
            }}
          />
        )}

        {showChangelog &&
          deviceTrust.pending.length === 0 &&
          createPortal(
            <ChangelogModal
              open={showChangelog}
              updateState={updateState}
              onCheckUpdate={() => void handleQuickCheckUpdate()}
              onOpenUpdatePanel={openUpdatePanel}
              onClose={() => setShowChangelog(false)}
            />,
            document.body,
          )}
      </Suspense>

      {toast && (
        <div
          className={`neko-toast ${
            toast.type === 'err' ? 'is-err' : toast.type === 'warn' ? 'is-warn' : ''
          }`}
          role="status"
        >
          <span
            className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-xs font-extrabold"
            style={{
              background:
                toast.type === 'ok'
                  ? 'var(--good-soft)'
                  : toast.type === 'warn'
                    ? 'var(--warn-soft)'
                    : 'var(--bad-soft)',
              color:
                toast.type === 'ok'
                  ? 'var(--good)'
                  : toast.type === 'warn'
                    ? 'var(--warn)'
                    : 'var(--bad)',
            }}
          >
            {toast.type === 'ok' ? (
              '✓'
            ) : toast.type === 'warn' ? (
              <AlertTriangle className="h-3 w-3" />
            ) : (
              '!'
            )}
          </span>
          <span className="min-w-0 flex-1 break-words">{toast.text}</span>
          {toast.actionLabel && toast.onAction && (
            <button
              type="button"
              onClick={toast.onAction}
              className="neko-toast-action shrink-0"
            >
              <span>{toast.actionLabel}</span>
              <ArrowRight className="h-3 w-3" />
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              if (toastTimerRef.current !== null) {
                window.clearTimeout(toastTimerRef.current)
                toastTimerRef.current = null
              }
              setToast(null)
            }}
            className="shrink-0 rounded-md p-0.5 opacity-60 transition hover:opacity-100"
            style={{ color: 'var(--muted)', background: 'transparent', border: 'none', cursor: 'pointer' }}
            aria-label="关闭通知"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      <NekoTooltipLayer />
    </div>
  )
}
