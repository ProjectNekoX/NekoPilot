import { useEffect, useState } from 'react'
import {
  Check,
  Copy,
  Eye,
  EyeOff,
  KeyRound,
  Laptop,
  Loader2,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Square,
  Trash2,
  X,
  Zap,
} from 'lucide-react'
import type {
  AppConfig,
  DeviceTrustState,
  EngineState,
  HealthSnapshot,
  OAuthState,
  TunnelStatus,
} from '../types'
import { backend } from '../wailsBridge'
import ConfirmModal, { type ConfirmModalState } from '../components/ConfirmModal'
import WebQuotaCard from '../components/WebQuotaCard'

interface Props {
  config: AppConfig | null
  configPath: string
  engineState: EngineState
  health: HealthSnapshot | null
  tunnelStatus: TunnelStatus
  deviceTrust: DeviceTrustState
  syncTick: number
  onRefresh: () => void
  onReloadDeviceTrust: () => void
  onRemoveTrustedDevice: (deviceKey: string) => Promise<void>
  onRenameTrustedDevice: (deviceKey: string, alias: string) => Promise<void>
  onNotify: (type: 'ok' | 'err', text: string) => void
  onPanicToggle: () => Promise<void>
}

export default function Dashboard({
  config,
  configPath,
  engineState,
  health,
  tunnelStatus,
  deviceTrust,
  syncTick,
  onRefresh,
  onReloadDeviceTrust,
  onRemoveTrustedDevice,
  onRenameTrustedDevice,
  onNotify,
  onPanicToggle,
}: Props) {
  const [showToken, setShowToken] = useState(false)
  const [showPasscode, setShowPasscode] = useState(true)
  const [showOAuthSecret, setShowOAuthSecret] = useState(false)
  const [oauthState, setOauthState] = useState<OAuthState | null>(null)
  const [passcodeRemainSec, setPasscodeRemainSec] = useState<number>(0)
  const [lockoutRemainSec, setLockoutRemainSec] = useState<number>(0)
  const [snippets, setSnippets] = useState<Record<string, string>>({})
  const [snippetTab, setSnippetTab] = useState<'http' | 'sse'>('http')
  const [copiedKey, setCopiedKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [refreshingOAuth, setRefreshingOAuth] = useState(false)
  const [refreshingDevices, setRefreshingDevices] = useState(false)
  const [editingDeviceKey, setEditingDeviceKey] = useState('')
  const [editingAlias, setEditingAlias] = useState('')
  const [savingAlias, setSavingAlias] = useState(false)
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  const executeConfirm = async () => {
    if (!confirmState) return
    setConfirmBusy(true)
    try {
      await confirmState.onConfirm()
      setConfirmState(null)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setConfirmBusy(false)
    }
  }

  const loadOAuthState = async (showAnim = false) => {
    if (!backend.isAvailable()) return
    const started = performance.now()
    if (showAnim) setRefreshingOAuth(true)
    try {
      const st = await backend.getOAuthState()
      setOauthState(st)
      setPasscodeRemainSec(Math.max(0, Math.round(st.passcode_expires_in_sec ?? 0)))
      setLockoutRemainSec(Math.max(0, Math.round(st.passcode_lockout_remaining_sec ?? 0)))
    } catch {
      // Engine may be booting
    } finally {
      if (showAnim) {
        const elapsed = performance.now() - started
        if (elapsed < 280) {
          await new Promise((r) => window.setTimeout(r, 280 - elapsed))
        }
        setRefreshingOAuth(false)
      }
    }
  }

  const handleRefreshDevices = async () => {
    if (refreshingDevices) return
    const started = performance.now()
    setRefreshingDevices(true)
    try {
      await Promise.all([Promise.resolve(onReloadDeviceTrust()), loadOAuthState(false)])
    } finally {
      const elapsed = performance.now() - started
      if (elapsed < 280) {
        await new Promise((r) => window.setTimeout(r, 280 - elapsed))
      }
      setRefreshingDevices(false)
    }
  }

  useEffect(() => {
    if (!backend.isAvailable()) return
    backend
      .getConnectionSnippets()
      .then(setSnippets)
      .catch(() => {})
    loadOAuthState()
  }, [config, tunnelStatus.public_url, tunnelStatus.running, syncTick, Boolean(health), engineState.pid])

  useEffect(() => {
    if (!backend.isAvailable() || !engineState.running) return
    const timer = window.setInterval(() => {
      loadOAuthState()
      onReloadDeviceTrust()
    }, 8000)
    return () => window.clearInterval(timer)
  }, [engineState.running])

  const passcodeIntervalSec =
    oauthState?.passcode_refresh_interval_sec ??
    config?.auth?.oauth?.passcode_refresh_interval_sec ??
    60

  useEffect(() => {
    if (!engineState.running || (passcodeIntervalSec <= 0 && lockoutRemainSec <= 0)) return
    const ticker = window.setInterval(() => {
      setPasscodeRemainSec((prev) => {
        if (passcodeIntervalSec <= 0) return 0
        if (prev <= 1) {
          loadOAuthState()
          return 0
        }
        return prev - 1
      })
      setLockoutRemainSec((prev) => (prev > 0 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(ticker)
  }, [engineState.running, passcodeIntervalSec, lockoutRemainSec > 0])

  const primaryToken = config?.auth?.tokens?.[0]?.token || ''
  const oauthClientId =
    oauthState?.static_client_id || config?.auth?.oauth?.static_client_id || 'nekopilot-client'
  const oauthClientSecret = config?.auth?.oauth?.static_client_secret || ''
  const oauthPasscode =
    oauthState?.approval_passcode || config?.auth?.oauth?.approval_passcode || '------'
  const oauthDiscoveryUrl =
    snippets.oauth_discovery_url ||
    `http://127.0.0.1:${config?.server.port ?? 8765}/.well-known/oauth-authorization-server`
  const isLocked = Boolean(health?.locked_down)
  const isTurbo = Boolean(health?.turbo_mode ?? config?.server?.turbo_mode)

  const copyText = async (key: string, text: string, label = '已复制到剪贴板') => {
    if (!text) return
    await navigator.clipboard.writeText(text)
    setCopiedKey(key)
    onNotify('ok', label)
    window.setTimeout(() => setCopiedKey(''), 1800)
  }

  const runAction = async (fn: () => Promise<void>, okMsg: string) => {
    setBusy(true)
    try {
      await fn()
      onNotify('ok', okMsg)
      window.setTimeout(onRefresh, 800)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleRotateToken = () => {
    setConfirmState({
      title: '确认轮换主 Bearer Token？',
      description: '将生成新的访问令牌并自动重启 MCP 引擎。所有正在使用旧 Token 连接的客户端将立即失效，需重新配置。',
      confirmLabel: '确认轮换并重启',
      tone: 'warn',
      onConfirm: async () => {
        setBusy(true)
        try {
          await backend.rotatePrimaryToken()
          onNotify('ok', '已生成新 Token 并重启引擎')
          window.setTimeout(onRefresh, 1000)
        } finally {
          setBusy(false)
        }
      },
    })
  }

  const handleRotatePasscode = async () => {
    setBusy(true)
    try {
      await backend.rotateOAuthPasscode()
      onNotify('ok', '已即时刷新 OAuth 6 位授权确认码')
      loadOAuthState()
      window.setTimeout(loadOAuthState, 300)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleRevokeSession = (tokenId: string, clientName?: string) => {
    setConfirmState({
      title: '确认撤销该 OAuth 会话授权？',
      description: '撤销后该客户端将立即失去访问权限，下次连接需重新进行 OAuth 授权确认。',
      detail: clientName ? `${clientName} (${tokenId})` : tokenId,
      confirmLabel: '确认撤销',
      tone: 'danger',
      onConfirm: async () => {
        await backend.revokeOAuthSession(tokenId)
        onNotify('ok', `已撤销 OAuth 会话 (${tokenId})`)
        loadOAuthState()
      },
    })
  }

  const activeEndpoint =
    snippets.streamable_http_url || `http://127.0.0.1:${config?.server.port ?? 8765}/mcp`

  return (
    <div className="space-y-3.5 pb-4">
      {/* NekoRelay-style Anime Hero Command Banner */}
      <section id="tour-hero-command" className={`neko-hero-command ${isLocked ? 'is-locked' : ''}`}>
        <div className="flex flex-col gap-2.5 z-10 min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <strong className="text-[20px] font-extrabold tracking-tight drop-shadow">
              {isLocked
                ? '沙箱已进入急停锁定'
                : engineState.running
                  ? isTurbo
                    ? 'Turbo 完全权限模式运行中'
                    : '本地 MCP 沙箱守护中'
                  : 'MCP 引擎尚未启动'}
            </strong>
            <span
              className={`neko-hero-pill ${
                isLocked ? 'locked' : engineState.running ? 'running' : ''
              }`}
              style={
                !isLocked && engineState.running && isTurbo
                  ? {
                      background: 'rgba(217, 119, 6, 0.42)',
                      borderColor: 'rgba(251, 191, 36, 0.72)',
                    }
                  : undefined
              }
            >
              {isTurbo && !isLocked ? (
                <Zap className="h-3 w-3 text-amber-200" />
              ) : (
                <span
                  className="inline-block h-2 w-2 rounded-full"
                  style={{
                    background: isLocked
                      ? '#fda4af'
                      : engineState.running
                        ? '#34d399'
                        : '#7dd3fc',
                  }}
                />
              )}
              <span>
                {isLocked
                  ? 'LOCKED'
                  : engineState.running
                    ? isTurbo
                      ? 'TURBO UNRESTRICTED'
                      : 'STRICT SANDBOX'
                    : 'STOPPED'}
              </span>
              {health && (
                <span className="mono border-l border-white/30 pl-2 opacity-90">
                  {Math.floor(health.uptime_sec)}s
                </span>
              )}
            </span>
          </div>

          <p className="m-0 text-xs text-purple-50/90 truncate drop-shadow-sm">
            {tunnelStatus.running && tunnelStatus.public_url
              ? `公网隧道已连通 · 管理面 127.0.0.1:${config?.server.admin_port ?? 8766} 物理隔离`
              : config?.server.public_base_url
                ? `外部隧道接入 (${config.server.public_base_url}) · ${isTurbo ? 'Turbo 完全权限模式' : '严格沙箱保护'}`
                : `${isTurbo ? 'Turbo 完全权限模式' : '本机严格沙箱模式'} · 配置: ${configPath || '...'}`}
          </p>

          {/* Endpoint + Quick Chips */}
          <div className="flex flex-wrap items-center gap-2">
            <div className="neko-endpoint-chip">
              <span className="opacity-75">MCP</span>
              <code className="mono font-semibold">{activeEndpoint}</code>
              <button
                onClick={() => copyText('hero_url', activeEndpoint, '已复制 MCP 地址')}
                className="ml-1 flex h-5 w-5 items-center justify-center rounded-md bg-white/15 hover:bg-white/25"
                data-tooltip="复制接入地址"
              >
                {copiedKey === 'hero_url' ? (
                  <Check className="h-3 w-3 text-emerald-300" />
                ) : (
                  <Copy className="h-3 w-3 text-white" />
                )}
              </button>
            </div>

            <div className="neko-endpoint-chip">
              <span className="opacity-75">放行 / 拦截</span>
              <span className="mono font-bold text-emerald-300">
                {health?.total_allowed ?? 0}
              </span>
              <span className="opacity-50">/</span>
              <span className="mono font-bold text-rose-300">
                {health?.total_denied ?? 0}
              </span>
            </div>
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center gap-2.5 pt-1">
            {!engineState.running ? (
              <button
                disabled={busy}
                onClick={() => runAction(() => backend.startEngine(), 'MCP 引擎已启动')}
                className="neko-hero-launch"
              >
                <Play className="h-3.5 w-3.5 fill-current" />
                启动 MCP 引擎
              </button>
            ) : (
              <button
                disabled={busy}
                onClick={() => runAction(() => backend.restartEngine(), 'MCP 引擎已重启')}
                className="neko-hero-launch"
              >
                <RotateCcw className={`h-3.5 w-3.5 ${busy ? 'animate-spin' : ''}`} />
                重启引擎
              </button>
            )}

            {engineState.running && (
              <button
                disabled={busy}
                onClick={() =>
                  setConfirmState({
                    title: '确认停止 MCP 引擎服务？',
                    description: '停止后所有正在连接的智能体客户端将立即断开，需手动重新启动引擎。',
                    confirmLabel: '确认停止',
                    tone: 'warn',
                    onConfirm: async () => {
                      await runAction(() => backend.stopEngine(), 'MCP 引擎已停止')
                    },
                  })
                }
                className="neko-hero-glass-btn"
              >
                <Square className="h-3.5 w-3.5" />
                停止服务
              </button>
            )}

            <button onClick={onPanicToggle} className="neko-hero-glass-btn">
              {isLocked ? (
                <>
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-300" />
                  解除急停锁定
                </>
              ) : (
                <>
                  <ShieldAlert className="h-3.5 w-3.5 text-rose-300" />
                  立即急停锁定
                </>
              )}
            </button>
          </div>
        </div>
      </section>

      {/* Web Quota Monitor: Claude / ChatGPT / Gemini 5h & Weekly */}
      <WebQuotaCard onNotify={onNotify} />

      {/* Bento Row 1: Credentials & Client JSON Snippet */}
      <div id="tour-credentials-row" className="grid grid-cols-1 gap-3.5 lg:grid-cols-12">
        {/* Left Card: Token & Telemetry */}
        <div className="neko-card lg:col-span-6 flex flex-col justify-between space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="m-0 text-[13.5px] font-bold whitespace-nowrap">访问凭证与端点</h2>
            <button
              disabled={busy}
              onClick={handleRotateToken}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
            >
              <RefreshCw className={`h-3 w-3 ${busy ? 'animate-spin' : ''}`} /> 轮换 Token
            </button>
          </div>

          <div className="neko-subbox flex items-center gap-2 px-3.5 py-2.5">
            <code
              className="mono flex-1 truncate text-[13px] font-semibold select-text"
              style={{ color: 'var(--accent)' }}
            >
              {showToken
                ? primaryToken
                : primaryToken
                  ? 'nekomcp_••••••••••••••••••••••••••••••••'
                  : '(未初始化)'}
            </code>
            <button
              onClick={() => setShowToken((v) => !v)}
              className="p-1 opacity-70 hover:opacity-100 shrink-0"
              data-tooltip="显示或隐藏"
            >
              {showToken ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
            </button>
            <button
              onClick={() => copyText('token', primaryToken, '已复制 Bearer Token')}
              className="p-1 opacity-70 hover:opacity-100 shrink-0"
              data-tooltip="复制 Token"
            >
              {copiedKey === 'token' ? (
                <Check className="h-4 w-4" style={{ color: 'var(--good)' }} />
              ) : (
                <Copy className="h-4 w-4" />
              )}
            </button>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="neko-subbox flex flex-col justify-between px-3.5 py-3">
              <div className="text-[11.5px] font-semibold" style={{ color: 'var(--muted)' }}>
                运行进程与管理隔离口
              </div>
              <div className="mt-2 flex items-baseline justify-between gap-2">
                <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  引擎 PID
                </span>
                <span className="mono text-[15px] font-extrabold tracking-tight">
                  {engineState.pid || '-'}
                </span>
              </div>
              <div
                className="mt-1.5 flex items-center justify-between gap-2 pt-1.5"
                style={{ borderTop: '1px dashed var(--line)' }}
              >
                <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  隔离管理口
                </span>
                <span
                  className="mono rounded-md px-2 py-0.5 text-[11.5px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  127.0.0.1:{config?.server.admin_port ?? 8766}
                </span>
              </div>
            </div>

            <div className="neko-subbox flex flex-col justify-between px-3.5 py-3">
              <div className="flex items-center justify-between">
                <span className="text-[11.5px] font-semibold" style={{ color: 'var(--muted)' }}>
                  已启用能力模块
                </span>
                <span className="mono text-[11px] font-bold" style={{ color: 'var(--accent)' }}>
                  {(health?.enabled_modules || []).length} / {Math.max(5, (health?.enabled_modules || []).length)}
                </span>
              </div>
              <div className="mt-2 grid grid-cols-2 gap-1.5">
                {(health?.enabled_modules || []).length > 0 ? (
                  health!.enabled_modules.map((m) => (
                    <span
                      key={m}
                      className="flex items-center justify-start gap-1.5 rounded-lg px-2.5 py-1 text-[11.5px] font-bold"
                      style={{
                        background: 'var(--accent-soft)',
                        color: 'var(--accent)',
                      }}
                    >
                      <span
                        className="inline-block h-1.5 w-1.5 rounded-full shrink-0"
                        style={{ background: 'var(--good)' }}
                      />
                      <span className="truncate">{m}</span>
                    </span>
                  ))
                ) : (
                  <span className="col-span-2 text-xs" style={{ color: 'var(--muted)' }}>
                    等待引擎就绪...
                  </span>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* Right Card: Client JSON Integration Snippet (Clean single-line header, zero overlap) */}
        <div className="neko-card lg:col-span-6 flex flex-col">
          <div className="mb-2.5 flex items-center justify-between gap-2">
            <h2 className="m-0 text-[13.5px] font-bold whitespace-nowrap">客户端接入片段</h2>
            <div className="flex items-center gap-1.5 shrink-0">
              <div className="neko-modes">
                <button
                  aria-pressed={snippetTab === 'http'}
                  onClick={() => setSnippetTab('http')}
                >
                  HTTP
                </button>
                <button
                  aria-pressed={snippetTab === 'sse'}
                  onClick={() => setSnippetTab('sse')}
                >
                  SSE
                </button>
              </div>
              <button
                onClick={() =>
                  copyText(
                    'snippet',
                    (snippetTab === 'http' ? snippets.mcp_json : snippets.sse_json) || '',
                    '已复制接入 JSON',
                  )
                }
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
              >
                {copiedKey === 'snippet' ? (
                  <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
                复制
              </button>
            </div>
          </div>

          <pre
            className="neko-subbox mono m-0 h-[138px] overflow-auto p-3 text-[11px] leading-relaxed select-text"
            style={{ color: 'var(--ink)' }}
          >
            {snippetTab === 'http' ? snippets.mcp_json : snippets.sse_json}
          </pre>
        </div>
      </div>

      {/* Bento Row 2: OAuth 2.1 Authorization & Separate Client ID / Secret Copy */}
      <div id="neko-oauth-section" className="neko-card relative overflow-hidden space-y-3 scroll-mt-3">
        {refreshingOAuth && <div className="neko-loading-bar" />}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <KeyRound className="h-4 w-4 shrink-0" style={{ color: 'var(--accent)' }} />
            <h2 className="m-0 text-[13.5px] font-bold whitespace-nowrap">
              OAuth 2.1 自动发现与授权连接
            </h2>
            <span
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold whitespace-nowrap"
              style={{
                background:
                  oauthState?.enabled ?? config?.auth?.oauth?.enabled
                    ? 'var(--good-soft)'
                    : 'var(--surface-soft)',
                color:
                  oauthState?.enabled ?? config?.auth?.oauth?.enabled
                    ? 'var(--good)'
                    : 'var(--muted)',
              }}
            >
              {oauthState?.enabled ?? config?.auth?.oauth?.enabled ? 'PKCE S256 已开启' : '已关闭'}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <button
              disabled={refreshingOAuth}
              onClick={() => void loadOAuthState(true)}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
            >
              <RefreshCw className={`h-3 w-3 ${refreshingOAuth ? 'animate-spin' : ''}`} />{' '}
              {refreshingOAuth ? '刷新中...' : '刷新会话'}
            </button>
            <button
              disabled={busy}
              onClick={handleRotatePasscode}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
            >
              {busy && <Loader2 className="h-3 w-3 animate-spin" />}
              刷新确认码
            </button>
          </div>
        </div>

        {/* Clean 2x2 Grid so every field is spacious and individually copyable */}
        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 text-xs">
          {/* 1. Approval Passcode */}
          <div className="neko-subbox px-3.5 py-2.5 space-y-1.5">
            <div className="flex items-center justify-between gap-2 text-[11px]">
              <span style={{ color: 'var(--muted)' }}>
                浏览器授权确认码 (Approval Passcode)
              </span>
              {lockoutRemainSec > 0 ? (
                <span
                  className="mono rounded-full px-2 py-0.5 text-[10px] font-bold"
                  style={{ background: 'var(--bad-soft)', color: 'var(--bad)' }}
                >
                  防爆破冷却 {lockoutRemainSec}s
                </span>
              ) : passcodeIntervalSec > 0 && engineState.running ? (
                <span
                  className="mono rounded-full px-2 py-0.5 text-[10px] font-bold"
                  style={{
                    background:
                      passcodeRemainSec <= 10 ? 'var(--warn-soft)' : 'var(--accent-soft)',
                    color: passcodeRemainSec <= 10 ? 'var(--warn)' : 'var(--accent)',
                  }}
                  data-tooltip-title="动态授权确认码"
                  data-tooltip={"按周期自动轮换，授权成功后立即失效。\n注：保留 15 秒宽限期，避免切换瞬间验证失败。"}
                >
                  {passcodeRemainSec}s 后自动刷新
                </span>
              ) : (
                <span
                  className="rounded-full px-2 py-0.5 text-[10px] font-semibold"
                  style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                >
                  静态确认码
                </span>
              )}
            </div>
            <div className="flex items-center justify-between gap-2">
              <code
                className="mono text-[15px] font-extrabold tracking-widest select-text"
                style={{ color: 'var(--accent)' }}
              >
                {showPasscode ? oauthPasscode : '••••••'}
              </code>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  onClick={() => setShowPasscode((v) => !v)}
                  className="p-1 opacity-70 hover:opacity-100"
                  data-tooltip="显示/隐藏确认码"
                >
                  {showPasscode ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                </button>
                <button
                  onClick={() => copyText('passcode', oauthPasscode, '已复制 6 位授权确认码')}
                  className="neko-btn neko-btn-soft py-0.5 px-2 text-[11px]"
                >
                  {copiedKey === 'passcode' ? (
                    <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
                  ) : (
                    <Copy className="h-3 w-3" />
                  )}
                  复制
                </button>
              </div>
            </div>
            {passcodeIntervalSec > 0 && engineState.running && (
              <div
                className="h-1 w-full overflow-hidden rounded-full"
                style={{ background: 'var(--line)' }}
              >
                <div
                  className="h-full rounded-full transition-all duration-1000 ease-linear"
                  style={{
                    width: `${Math.min(100, Math.max(0, (passcodeRemainSec / passcodeIntervalSec) * 100))}%`,
                    background:
                      passcodeRemainSec <= 10
                        ? 'var(--warn)'
                        : 'linear-gradient(90deg, var(--accent), var(--accent-2))',
                  }}
                />
              </div>
            )}
          </div>

          {/* 2. Discovery URL */}
          <div className="neko-subbox px-3.5 py-2.5 space-y-1">
            <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
              OAuth 自动发现端点 (Discovery URL)
            </div>
            <div className="flex items-center justify-between gap-2">
              <code className="mono truncate text-[11.5px] select-text">{oauthDiscoveryUrl}</code>
              <button
                onClick={() => copyText('oauth_disc', oauthDiscoveryUrl, '已复制发现端点 URL')}
                className="neko-btn neko-btn-soft py-0.5 px-2 text-[11px] shrink-0"
              >
                {copiedKey === 'oauth_disc' ? (
                  <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
                复制
              </button>
            </div>
          </div>

          {/* 3. Standalone Client ID */}
          <div className="neko-subbox px-3.5 py-2.5 space-y-1">
            <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
              预置 Client ID
            </div>
            <div className="flex items-center justify-between gap-2">
              <code className="mono truncate text-[12px] font-semibold select-text">
                {oauthClientId}
              </code>
              <button
                onClick={() => copyText('oauth_cid', oauthClientId, '已复制 Client ID')}
                className="neko-btn neko-btn-soft py-0.5 px-2 text-[11px] shrink-0"
              >
                {copiedKey === 'oauth_cid' ? (
                  <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
                复制 ID
              </button>
            </div>
          </div>

          {/* 4. Standalone Client Secret */}
          <div className="neko-subbox px-3.5 py-2.5 space-y-1">
            <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
              预置 Client Secret (密钥)
            </div>
            <div className="flex items-center justify-between gap-2">
              <code className="mono truncate text-[12px] font-semibold select-text">
                {showOAuthSecret
                  ? oauthClientSecret || '(未配置)'
                  : oauthClientSecret
                    ? 'nekosec_••••••••••••••••••••••••'
                    : '(未配置)'}
              </code>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  onClick={() => setShowOAuthSecret((v) => !v)}
                  className="p-1 opacity-70 hover:opacity-100"
                  data-tooltip="显示/隐藏密钥"
                >
                  {showOAuthSecret ? (
                    <EyeOff className="h-3.5 w-3.5" />
                  ) : (
                    <Eye className="h-3.5 w-3.5" />
                  )}
                </button>
                <button
                  onClick={() => copyText('oauth_secret', oauthClientSecret, '已复制 Client Secret')}
                  className="neko-btn neko-btn-soft py-0.5 px-2 text-[11px]"
                >
                  {copiedKey === 'oauth_secret' ? (
                    <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
                  ) : (
                    <Copy className="h-3 w-3" />
                  )}
                  复制密钥
                </button>
              </div>
            </div>
          </div>
        </div>

        {/* Active OAuth Sessions */}
        {(oauthState?.sessions?.length ?? 0) > 0 ? (
          <div className="space-y-1.5">
            <div className="text-[11.5px] font-semibold" style={{ color: 'var(--muted)' }}>
              已授权的 OAuth 会话 ({oauthState!.sessions.length})
            </div>
            {oauthState!.sessions.map((s) => {
              const matchedDev = s.device_key
                ? deviceTrust.trusted.find((d) => d.device_key === s.device_key)
                : undefined
              const devId = s.device_id || matchedDev?.machine_id || ''
              const devAlias = s.device_alias || matchedDev?.alias || ''
              const devEnv = s.device_label || matchedDev?.user_agent || matchedDev?.label || ''
              const devDisplay = devAlias || devEnv
              const enabledMods = health?.enabled_modules || []
              const missingMods = enabledMods.filter((m) => !s.allowed_modules.includes(m))
              return (
                <div
                  key={s.token_id}
                  className="neko-subbox flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span className="font-bold">{s.client_name}</span>
                    <span className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                      {s.token_id}
                    </span>
                    {(devDisplay || devId) && (
                      <span
                        className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold"
                        style={{
                          background: 'var(--surface-soft)',
                          color: 'var(--ink)',
                          border: '1px solid var(--line)',
                        }}
                        data-tooltip={
                          devId
                            ? `所属设备：${devDisplay ? `${devDisplay} (${devId})` : devId}`
                            : `所属设备：${devDisplay}`
                        }
                      >
                        <Laptop className="h-3 w-3 shrink-0" style={{ color: 'var(--accent)' }} />
                        {devDisplay && <span className="truncate max-w-[140px]">{devDisplay}</span>}
                        {devId && (
                          <code className="mono text-[10px]" style={{ color: 'var(--accent)' }}>
                            {devId}
                          </code>
                        )}
                      </span>
                    )}
                    <div className="flex flex-wrap gap-1">
                      {s.allowed_modules.map((m) => (
                        <span
                          key={m}
                          className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          {m}
                        </span>
                      ))}
                      {missingMods.length > 0 && (
                        <span
                          className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                          data-tooltip={`该会话签发时未包含当前已启用的新模块（${missingMods.join(', ')}），调用相关工具会返回 MODULE_SCOPE_DENIED；请点击右侧「撤销授权」并在客户端重新授权。`}
                        >
                          缺少模块: {missingMods.join(', ')} · 需重授权
                        </span>
                      )}
                    </div>
                  </div>
                  <button
                    onClick={() => handleRevokeSession(s.token_id, s.client_name)}
                    className="neko-btn py-1 px-2 text-[11px]"
                    style={{ color: 'var(--bad)' }}
                  >
                    <Trash2 className="h-3 w-3" /> 撤销授权
                  </button>
                </div>
              )
            })}
          </div>
        ) : (
          <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
            提示：支持 MCP OAuth 的 Web 客户端可直接填入 MCP 地址并在弹出页输入 6 位确认码；如需手动配置 OAuth 凭据，可直接分别复制上方 Client ID 与密钥。
          </div>
        )}
      </div>

      {/* Bento Row 3: Trusted Devices (Local 2FA Device Trust List) */}
      <div className="neko-card relative overflow-hidden space-y-3">
        {refreshingDevices && <div className="neko-loading-bar" />}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Laptop className="h-4 w-4 shrink-0" style={{ color: 'var(--accent)' }} />
            <h2 className="m-0 text-[13.5px] font-bold whitespace-nowrap">
              信任设备名单 (Device Trust 2FA)
            </h2>
            <span
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold whitespace-nowrap"
              style={{
                background:
                  deviceTrust.enabled ?? config?.auth?.device_trust?.enabled ?? true
                    ? 'var(--good-soft)'
                    : 'var(--surface-soft)',
                color:
                  deviceTrust.enabled ?? config?.auth?.device_trust?.enabled ?? true
                    ? 'var(--good)'
                    : 'var(--muted)',
              }}
            >
              {deviceTrust.enabled ?? config?.auth?.device_trust?.enabled ?? true
                ? '新设备二次确认已开启'
                : '二次确认已关闭'}
            </span>
            <span
              className="mono rounded-full px-2 py-0.5 text-[10.5px] font-bold"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              {deviceTrust.trusted.length} 台已信任
            </span>
          </div>
          <button
            disabled={refreshingDevices}
            onClick={() => void handleRefreshDevices()}
            className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
          >
            <RefreshCw className={`h-3 w-3 ${refreshingDevices ? 'animate-spin' : ''}`} />{' '}
            {refreshingDevices ? '刷新中...' : '刷新名单'}
          </button>
        </div>

        {deviceTrust.trusted.length > 0 ? (
          <div className="space-y-1.5">
            {deviceTrust.trusted.map((dev) => {
              const lastSeen = dev.last_seen_at
                ? new Date(dev.last_seen_at * 1000).toLocaleString('zh-CN', { hour12: false })
                : '-'
              const deviceId = dev.machine_id || dev.device_key
              const clientList =
                dev.clients && dev.clients.length > 0
                  ? dev.clients
                  : dev.client_name
                    ? [dev.client_name]
                    : []
              const sourceLabel =
                dev.machine_id_source === 'device_id' || dev.machine_id_source === 'machine_code'
                  ? '设备 ID 识别'
                  : dev.machine_id_source === 'legacy'
                    ? '旧版迁移'
                    : '派生设备 ID'
              const isEditing = editingDeviceKey === dev.device_key
              const submitAlias = async () => {
                setSavingAlias(true)
                try {
                  await onRenameTrustedDevice(dev.device_key, editingAlias)
                  setEditingDeviceKey('')
                  loadOAuthState()
                } finally {
                  setSavingAlias(false)
                }
              }
              return (
                <div
                  key={dev.device_key}
                  className="neko-subbox flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {isEditing ? (
                        <div className="flex items-center gap-1.5">
                          <input
                            value={editingAlias}
                            onChange={(e) => setEditingAlias(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') submitAlias()
                              if (e.key === 'Escape') setEditingDeviceKey('')
                            }}
                            placeholder="输入备注名（如 主力机-Edge）"
                            maxLength={48}
                            autoFocus
                            className="neko-input py-0.5 px-2 text-xs w-44"
                          />
                          <button
                            type="button"
                            disabled={savingAlias}
                            onClick={submitAlias}
                            className="neko-btn neko-btn-primary py-0.5 px-2 text-[11px]"
                          >
                            <Check className="h-3 w-3" /> 保存
                          </button>
                          <button
                            type="button"
                            disabled={savingAlias}
                            onClick={() => setEditingDeviceKey('')}
                            className="neko-btn neko-btn-soft py-0.5 px-1.5 text-[11px]"
                            data-tooltip="取消"
                          >
                            <X className="h-3 w-3" />
                          </button>
                        </div>
                      ) : (
                        <>
                          {dev.alias ? (
                            <span className="font-extrabold">{dev.alias}</span>
                          ) : null}
                          <code
                            className="mono rounded-md px-2 py-0.5 text-[11.5px] font-bold select-text"
                            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                            data-tooltip={`设备 ID (${sourceLabel})`}
                          >
                            {deviceId}
                          </code>
                          <button
                            type="button"
                            onClick={() => copyText(`dev_${dev.device_key}`, deviceId, '已复制设备 ID')}
                            className="p-0.5 opacity-60 hover:opacity-100"
                            data-tooltip="复制设备 ID"
                          >
                            {copiedKey === `dev_${dev.device_key}` ? (
                              <Check className="h-3 w-3" style={{ color: 'var(--good)' }} />
                            ) : (
                              <Copy className="h-3 w-3" />
                            )}
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingDeviceKey(dev.device_key)
                              setEditingAlias(dev.alias || '')
                            }}
                            className="p-0.5 opacity-60 hover:opacity-100"
                            data-tooltip="编辑设备备注名"
                          >
                            <Pencil className="h-3 w-3" />
                          </button>
                        </>
                      )}
                      <span className="font-semibold" style={{ color: dev.alias ? 'var(--muted)' : 'var(--ink)' }}>
                        {dev.user_agent || dev.label}
                      </span>
                      <span
                        className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                        style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                      >
                        {dev.auth_type === 'oauth' ? 'OAuth 2.1' : 'Bearer Token'}
                      </span>
                      {clientList.map((cli) => (
                        <span
                          key={cli}
                          className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          {cli}
                        </span>
                      ))}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px]" style={{ color: 'var(--muted)' }}>
                      <span>最近活跃：{lastSeen}</span>
                      {dev.remote_ip && (
                        <span>
                          · 最近 IP：<code className="mono">{dev.remote_ip}</code>
                        </span>
                      )}
                      {dev.redirect_host && <span>· 回调域：{dev.redirect_host}</span>}
                    </div>
                  </div>
                  <button
                    onClick={() =>
                      setConfirmState({
                        title: '确认移除该信任设备？',
                        description:
                          '移除后该设备将被撤销信任状态，若存在关联的 OAuth 会话或后续重新连接，将需要重新通过本机二次确认。',
                        detail: dev.alias ? `${dev.alias} (${deviceId})` : deviceId,
                        confirmLabel: '确认移除',
                        tone: 'danger',
                        onConfirm: async () => {
                          await onRemoveTrustedDevice(dev.device_key)
                          loadOAuthState()
                        },
                      })
                    }
                    className="neko-btn py-1 px-2.5 text-[11px] shrink-0"
                    style={{ color: 'var(--bad)' }}
                  >
                    <Trash2 className="h-3 w-3" /> 移除信任
                  </button>
                </div>
              )
            })}
          </div>
        ) : (
          <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
            暂无已信任设备。信任名单现按设备 ID（dev_xxxxxxxxxxxx）识别：同一设备上的不同应用或网络 IP 变更无需重复确认，可点击铅笔图标自定义备注名，上方 OAuth 会话将同步关联显示。
          </div>
        )}
      </div>

      <ConfirmModal
        state={confirmState}
        busy={confirmBusy}
        onCancel={() => setConfirmState(null)}
        onConfirm={executeConfirm}
      />
    </div>
  )
}
