import { useMemo, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  ExternalLink,
  Globe,
  Loader2,
  Play,
  Radar,
  Save,
  Sparkles,
  Square,
} from 'lucide-react'
import type {
  AppConfig,
  DiscoveredTunnel,
  HealthSnapshot,
  ObservedIPRecord,
  TunnelDiscoveryResult,
  TunnelStatus,
} from '../types'
import { backend } from '../wailsBridge'

function isLikelyLocalIP(ip: string): boolean {
  const c = ip.trim().toLowerCase()
  return c === '127.0.0.1' || c === '::1' || c === 'localhost' || c.startsWith('127.')
}

function buildIpRecords(
  lastIp?: string,
  lastIsLocal?: boolean,
  lastLocalKind?: string,
  recentIps?: string[],
  ipRecords?: ObservedIPRecord[],
): ObservedIPRecord[] {
  if (ipRecords && ipRecords.length > 0) {
    return ipRecords
  }
  const list: ObservedIPRecord[] = []
  const seen = new Set<string>()
  const pushIp = (ip: string, isLocal?: boolean, kind?: string) => {
    const cleaned = ip.trim()
    if (!cleaned || seen.has(cleaned)) return
    seen.add(cleaned)
    const local = typeof isLocal === 'boolean' ? isLocal : isLikelyLocalIP(cleaned)
    list.push({
      ip: cleaned,
      is_local: local,
      local_kind: kind || (isLikelyLocalIP(cleaned) ? 'loopback' : ''),
    })
  }
  if (lastIp) {
    pushIp(lastIp, lastIsLocal, lastLocalKind)
  }
  for (const ip of recentIps ?? []) {
    pushIp(ip)
  }
  return list
}

function localIpKindText(kind?: string): string {
  if (kind === 'loopback') return '本机回环 IP'
  if (kind === 'local_interface') return '本机网卡 IP'
  return '本机 IP'
}

interface Props {
  config: AppConfig
  health: HealthSnapshot | null
  tunnelStatus: TunnelStatus
  onSaveConfig: (cfg: AppConfig) => Promise<void>
  onNotify: (type: 'ok' | 'err', text: string) => void
}

function hostCoveredByAllowlist(hostname: string, allowedHosts: string[]): boolean {
  const h = hostname.trim().toLowerCase()
  if (!h) return true
  if (h === '127.0.0.1' || h === 'localhost' || h === '::1') return true
  for (const raw of allowedHosts) {
    const pat = raw.trim().toLowerCase()
    if (!pat) continue
    if (pat === h) return true
    if (pat.startsWith('*.') && h.endsWith(pat.slice(1))) return true
  }
  return false
}

function normalizeBaseUrl(raw: string): string {
  let u = raw.trim().replace(/\/+$/, '')
  if (u.toLowerCase().endsWith('/mcp')) {
    u = u.slice(0, -4).replace(/\/+$/, '')
  }
  return u
}

function providerLabel(provider: string): string {
  switch (provider) {
    case 'ngrok':
      return 'ngrok'
    case 'cloudflared':
      return 'Cloudflare'
    case 'frpc':
      return 'FRP'
    case 'cpolar':
      return 'cpolar'
    case 'observed':
      return '请求捕获'
    case 'builtin':
      return '内置隧道'
    default:
      return provider
  }
}

export default function Tunnel({ config, health, tunnelStatus, onSaveConfig, onNotify }: Props) {
  const [draft, setDraft] = useState<AppConfig>(() => JSON.parse(JSON.stringify(config)))
  const [busy, setBusy] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [discovery, setDiscovery] = useState<TunnelDiscoveryResult | null>(null)

  const currentPublicUrl = normalizeBaseUrl(draft.server.public_base_url || '')
  const observedUrls = useMemo(() => health?.observed_public_urls ?? [], [health?.observed_public_urls])

  const buildConfigWithPublicUrl = (rawUrl: string): { nextCfg: AppConfig; addedHost: string } => {
    const cleaned = normalizeBaseUrl(rawUrl)
    let addedHost = ''
    const nextHosts = [...(draft.server.allowed_hosts ?? [])]
    if (cleaned) {
      try {
        const parsed = new URL(cleaned)
        const host = parsed.hostname.toLowerCase()
        if (host && !hostCoveredByAllowlist(host, nextHosts)) {
          nextHosts.push(host)
          addedHost = host
        }
      } catch {
        // Ignore malformed URL during manual typing
      }
    }
    const nextCfg: AppConfig = {
      ...draft,
      server: {
        ...draft.server,
        public_base_url: cleaned,
        allowed_hosts: nextHosts,
      },
    }
    return { nextCfg, addedHost }
  }

  const handleSave = async () => {
    setBusy(true)
    try {
      const { nextCfg, addedHost } = buildConfigWithPublicUrl(draft.server.public_base_url || '')
      setDraft(nextCfg)
      await onSaveConfig(nextCfg)
      if (addedHost) {
        onNotify('ok', `已自动将 ${addedHost} 加入 Host 白名单并重启生效`)
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleApplyDiscovered = async (rawUrl: string, saveNow: boolean) => {
    const { nextCfg, addedHost } = buildConfigWithPublicUrl(rawUrl)
    setDraft(nextCfg)
    if (!saveNow) {
      onNotify(
        'ok',
        addedHost
          ? `已填入公网地址并预加入 Host 白名单 (${addedHost})，点击「保存并重启生效」即可启用`
          : '已填入公网地址，点击「保存并重启生效」即可启用',
      )
      return
    }
    setBusy(true)
    try {
      await onSaveConfig(nextCfg)
      onNotify(
        'ok',
        addedHost
          ? `已保存公网地址，自动放行 Host (${addedHost}) 并重启引擎`
          : '已填入并保存公网地址，引擎已重启生效',
      )
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusy(false)
    }
  }

  const handleScanTunnels = async () => {
    if (!backend.isAvailable() || scanning) return
    setScanning(true)
    try {
      const res = await backend.discoverExternalTunnels()
      setDiscovery(res)
      const readyCount = res.items.filter((i) => i.status === 'ready' && i.public_url).length
      if (readyCount > 0) {
        onNotify('ok', `探测到 ${readyCount} 个可用公网入口，可一键填入`)
      } else if (res.items.length > 0) {
        onNotify('ok', `检测到 ${res.items.length} 个本地隧道进程，请查看下方提示`)
      } else {
        onNotify('ok', '未扫描到运行中的第三方隧道，完成一次外部访问后也可自动捕获')
      }
    } catch (e) {
      onNotify('err', `扫描隧道失败: ${String(e)}`)
    } finally {
      setScanning(false)
    }
  }

  const handleOpenDashboard = async (dashUrl: string) => {
    if (!dashUrl || !backend.isAvailable()) return
    try {
      await backend.openExternalURL(dashUrl)
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const handleToggleTunnel = async () => {
    setBusy(true)
    try {
      if (tunnelStatus.running) {
        await backend.stopTunnel()
        onNotify('ok', '隧道已停止')
      } else {
        await onSaveConfig(draft)
        await backend.startTunnel()
        onNotify('ok', '隧道启动中，公网域名分配后将自动同步至 Host 白名单')
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusy(false)
    }
  }

  const publicMcpUrl = tunnelStatus.public_url ? `${tunnelStatus.public_url}/mcp` : ''

  return (
    <div className="space-y-4 pb-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">公网安全隧道</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            仅映射数据面 127.0.0.1:{config.server.port} 供云端 Web 智能体回调；管理面 8766 永不出本机
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button disabled={busy} onClick={handleSave} className="neko-btn neko-btn-soft">
            <Save className="h-3.5 w-3.5" /> 保存设置
          </button>
          <button
            disabled={busy || draft.tunnel.provider === 'none'}
            onClick={handleToggleTunnel}
            className={`neko-btn ${tunnelStatus.running ? 'neko-btn-danger' : 'neko-btn-primary'}`}
          >
            {tunnelStatus.running ? (
              <>
                <Square className="h-3.5 w-3.5" /> 停止隧道
              </>
            ) : (
              <>
                <Play className="h-3.5 w-3.5" /> 启动隧道
              </>
            )}
          </button>
        </div>
      </div>

      {/* Security Reminder */}
      <div
        className="neko-card flex items-start gap-3 text-xs"
        style={{
          background: 'var(--warn-soft)',
          borderColor: 'rgba(217, 119, 6, 0.34)',
        }}
      >
        <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" style={{ color: 'var(--warn)' }} />
        <div>
          开启公网隧道前请确认：已启用强 Bearer Token、仅按需开启必要模块且工作区不含敏感密钥。异常时随时按{' '}
          <kbd className="mono rounded px-1.5 py-0.5 font-bold" style={{ background: 'var(--surface-strong)' }}>
            Ctrl+Alt+Shift+K
          </kbd>{' '}
          立即急停锁定。
        </div>
      </div>

      {/* Live Public URL */}
      {tunnelStatus.running && (
        <div
          className="neko-card space-y-2"
          style={{
            background: 'var(--good-soft)',
            borderColor: 'rgba(14, 165, 122, 0.36)',
          }}
        >
          <div className="flex items-center gap-2 text-xs font-bold" style={{ color: 'var(--good)' }}>
            <Globe className="h-4 w-4" />
            公网 HTTPS MCP 地址已就绪（已自动加入 Host 白名单）
          </div>
          <div className="neko-subbox flex items-center gap-2 px-3 py-2">
            <code className="mono flex-1 text-xs font-bold" style={{ color: 'var(--accent)' }}>
              {publicMcpUrl || '正在等待隧道分配公网域名...'}
            </code>
            {publicMcpUrl && (
              <button
                onClick={async () => {
                  await navigator.clipboard.writeText(publicMcpUrl)
                  onNotify('ok', '已复制公网 MCP 地址')
                }}
                className="p-1 opacity-70 hover:opacity-100"
              >
                <Copy className="h-4 w-4" />
              </button>
            )}
          </div>
        </div>
      )}

      {/* External Tunnel Public Base URL + Active Scanner + Passive Capture */}
      <div className="neko-card relative space-y-3 overflow-hidden">
        {scanning && <div className="neko-loading-bar" />}
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1">
            <h2 className="m-0 text-[13.5px] font-bold">外部隧道公网地址（适配 cpolar / ngrok / FRP / 自建反代）</h2>
            <p className="m-0 mt-0.5 text-[11.5px]" style={{ color: 'var(--muted)' }}>
              填写公网 HTTPS 根地址（不要带 /mcp），保存时将自动联动放行 Host 白名单；支持点击「扫描本机隧道」主动探测，或从外部访问请求中自动捕获并一键回填。
            </p>
          </div>
          <button
            type="button"
            disabled={scanning}
            onClick={handleScanTunnels}
            className="neko-btn neko-btn-soft shrink-0 text-xs"
            title="并发扫描本机 ngrok、cloudflared、frpc、cpolar 进程/接口，并汇总引擎已捕获的外部入口"
          >
            {scanning ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Radar className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
            )}
            {scanning ? '扫描中...' : '扫描本机隧道'}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            value={draft.server.public_base_url || ''}
            onChange={(e) =>
              setDraft({
                ...draft,
                server: { ...draft.server, public_base_url: e.target.value.trim() },
              })
            }
            placeholder="例如 https://your-tunnel.example.com（留空则按请求头动态识别）"
            className="neko-input mono flex-1 min-w-[260px]"
          />
          <button disabled={busy} onClick={handleSave} className="neko-btn neko-btn-primary">
            <Save className="h-3.5 w-3.5" /> 保存并重启生效
          </button>
        </div>

        {/* Live Passively Captured External URLs (shown immediately even before manual scan) */}
        {observedUrls.length > 0 && !discovery && (
          <div
            className="rounded-xl p-3 space-y-2 text-xs"
            style={{
              background: 'var(--accent-soft)',
              border: '1px solid var(--line-strong)',
            }}
          >
            <div className="flex items-center gap-1.5 font-bold" style={{ color: 'var(--accent)' }}>
              <Sparkles className="h-3.5 w-3.5" />
              <span>已从近期外部访问请求自动捕获公网入口（一键回填）</span>
            </div>
            <div className="space-y-1.5">
              {observedUrls.slice(0, 3).map((obs) => {
                const isCurrent = normalizeBaseUrl(obs.url) === currentPublicUrl
                const ipRecords = buildIpRecords(
                  obs.last_client_ip,
                  obs.last_client_ip_is_local,
                  obs.last_client_ip_local_kind,
                  obs.recent_ips,
                  obs.ip_records,
                )
                const hasLocalIp = ipRecords.some((r) => r.is_local)
                return (
                  <div
                    key={obs.url}
                    className="neko-subbox flex flex-wrap items-center justify-between gap-2 px-3 py-2"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <code className="mono font-bold text-xs select-text" style={{ color: 'var(--accent)' }}>
                          {obs.url}
                        </code>
                        <span
                          className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          已访问 {obs.hits} 次
                        </span>
                        {isCurrent && (
                          <span
                            className="inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[10px] font-bold"
                            style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                          >
                            <CheckCircle2 className="h-2.5 w-2.5" /> 当前已使用
                          </span>
                        )}
                      </div>
                      {ipRecords.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                          <span style={{ color: 'var(--muted)' }}>请求 IP：</span>
                          {ipRecords.slice(0, 5).map((rec, i) => (
                            <span
                              key={`${rec.ip}-${i}`}
                              className="mono inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold select-text"
                              style={{
                                background: rec.is_local ? 'var(--warn-soft)' : 'var(--surface-soft)',
                                color: rec.is_local ? 'var(--warn)' : 'var(--ink)',
                                border: rec.is_local
                                  ? '1px solid rgba(217, 119, 6, 0.35)'
                                  : '1px solid var(--line)',
                              }}
                              title={
                                rec.is_local
                                  ? `检测到${localIpKindText(rec.local_kind)}：可能是本机访问，或反代/隧道未透传 X-Forwarded-For / X-Real-IP`
                                  : '外部客户端来源 IP'
                              }
                            >
                              <span>{rec.ip}</span>
                              {rec.is_local && (
                                <span className="font-sans text-[9.5px] font-bold">
                                  ({localIpKindText(rec.local_kind)})
                                </span>
                              )}
                            </span>
                          ))}
                          {ipRecords.length > 5 && (
                            <span style={{ color: 'var(--muted)' }}>
                              等 {ipRecords.length} 个 IP
                            </span>
                          )}
                        </div>
                      )}
                      {hasLocalIp && (
                        <div
                          className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-[10.5px]"
                          style={{
                            background: 'var(--warn-soft)',
                            color: 'var(--warn)',
                          }}
                        >
                          <AlertTriangle className="h-3 w-3 shrink-0" />
                          <span>
                            提示：记录中包含本机 IP，通常表示请求来自本机测试，或隧道/反代未透传真实来源 IP（X-Forwarded-For / X-Real-IP）。
                          </span>
                        </div>
                      )}
                    </div>
                    {!isCurrent && (
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleApplyDiscovered(obs.url, false)}
                          className="neko-btn neko-btn-soft py-1 px-2 text-[11px]"
                        >
                          填入
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => handleApplyDiscovered(obs.url, true)}
                          className="neko-btn neko-btn-primary py-1 px-2.5 text-[11px]"
                        >
                          填入并保存
                        </button>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        )}

        {/* Active Local Tunnel Discovery Results */}
        {discovery && (
          <div
            className="rounded-xl p-3 space-y-2 text-xs"
            style={{
              background: 'var(--surface-soft)',
              border: '1px solid var(--line)',
            }}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-bold">
                扫描结果（目标端口 <code className="mono">{discovery.target_port}</code>）
              </span>
              <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                共发现 {discovery.items.length} 条记录
              </span>
            </div>

            {discovery.items.length === 0 ? (
              <div className="py-4 text-center text-xs" style={{ color: 'var(--muted)' }}>
                未探测到运行中的 ngrok / cloudflared / frpc / cpolar 隧道，且引擎暂未捕获到外部访问域名。
              </div>
            ) : (
              <div className="space-y-2">
                {discovery.items.map((item: DiscoveredTunnel, idx: number) => {
                  const isReady = item.status === 'ready' && Boolean(item.public_url)
                  const isCurrent = isReady && normalizeBaseUrl(item.public_url) === currentPublicUrl
                  const ipRecords = buildIpRecords(
                    item.last_client_ip,
                    item.last_client_ip_is_local,
                    item.last_client_ip_local_kind,
                    item.recent_ips,
                    item.ip_records,
                  )
                  const hasLocalIp = ipRecords.some((r) => r.is_local)
                  return (
                    <div
                      key={`${item.provider}-${item.public_url || item.status}-${idx}`}
                      className="neko-subbox flex flex-wrap items-start justify-between gap-3 px-3 py-2.5"
                    >
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                          >
                            {providerLabel(item.provider)}
                          </span>
                          <span className="font-bold">{item.name}</span>
                          {item.matches_port && (
                            <span
                              className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                            >
                              匹配端口 {discovery.target_port}
                            </span>
                          )}
                          {item.status === 'needs_login' && (
                            <span
                              className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                            >
                              本地面板需登录
                            </span>
                          )}
                          {item.status === 'running_no_url' && (
                            <span
                              className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                            >
                              进程运行中
                            </span>
                          )}
                          {isCurrent && (
                            <span
                              className="inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                            >
                              <CheckCircle2 className="h-2.5 w-2.5" /> 当前已使用
                            </span>
                          )}
                        </div>

                        {item.public_url && (
                          <code
                            className="mono block break-all text-xs font-bold select-text"
                            style={{ color: 'var(--accent)' }}
                          >
                            {item.public_url}
                          </code>
                        )}
                        {ipRecords.length > 0 && (
                          <div className="flex flex-wrap items-center gap-1.5 text-[11px] pt-0.5">
                            <span style={{ color: 'var(--muted)' }}>请求 IP：</span>
                            {ipRecords.slice(0, 5).map((rec, i) => (
                              <span
                                key={`${rec.ip}-${i}`}
                                className="mono inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold select-text"
                                style={{
                                  background: rec.is_local ? 'var(--warn-soft)' : 'var(--surface-soft)',
                                  color: rec.is_local ? 'var(--warn)' : 'var(--ink)',
                                  border: rec.is_local
                                    ? '1px solid rgba(217, 119, 6, 0.35)'
                                    : '1px solid var(--line)',
                                }}
                                title={
                                  rec.is_local
                                    ? `检测到${localIpKindText(rec.local_kind)}：可能是本机访问，或反代/隧道未透传 X-Forwarded-For / X-Real-IP`
                                    : '外部客户端来源 IP'
                                }
                              >
                                <span>{rec.ip}</span>
                                {rec.is_local && (
                                  <span className="font-sans text-[9.5px] font-bold">
                                    ({localIpKindText(rec.local_kind)})
                                  </span>
                                )}
                              </span>
                            ))}
                          </div>
                        )}
                        {hasLocalIp && (
                          <div
                            className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-[10.5px]"
                            style={{
                              background: 'var(--warn-soft)',
                              color: 'var(--warn)',
                            }}
                          >
                            <AlertTriangle className="h-3 w-3 shrink-0" />
                            <span>
                              提示：记录中包含本机 IP，通常表示请求来自本机测试，或隧道/反代未透传真实来源 IP（X-Forwarded-For / X-Real-IP）。
                            </span>
                          </div>
                        )}
                        <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                          {item.detail}
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                        {isReady && !isCurrent && (
                          <>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => handleApplyDiscovered(item.public_url, false)}
                              className="neko-btn neko-btn-soft py-1 px-2 text-[11px]"
                            >
                              填入
                            </button>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => handleApplyDiscovered(item.public_url, true)}
                              className="neko-btn neko-btn-primary py-1 px-2.5 text-[11px]"
                            >
                              填入并保存
                            </button>
                          </>
                        )}
                        {item.dashboard_url && (
                          <button
                            type="button"
                            onClick={() => handleOpenDashboard(item.dashboard_url)}
                            className="neko-btn neko-btn-soft py-1 px-2 text-[11px]"
                            title={`在浏览器中打开 ${item.dashboard_url}`}
                          >
                            <ExternalLink className="h-3 w-3" /> 打开面板
                          </button>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Provider Selection */}
      <div className="neko-card space-y-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          {[
            { id: 'none', title: '仅本机模式', desc: '不启动隧道，仅本机浏览器与内网服务直连' },
            { id: 'cloudflare', title: 'Cloudflare Tunnel', desc: '零公网 IP，支持 Quick 临时域名或 Named 固定域名' },
            { id: 'frp', title: 'FRP 反向代理', desc: '通过自有公网服务器 frps 暴露 HTTPS 入口' },
          ].map((item) => {
            const active = draft.tunnel.provider === item.id
            return (
              <button
                key={item.id}
                onClick={() =>
                  setDraft({ ...draft, tunnel: { ...draft.tunnel, provider: item.id } })
                }
                className="rounded-2xl p-3.5 text-left transition"
                style={{
                  background: active ? 'var(--accent-soft)' : 'var(--surface-soft)',
                  border: active
                    ? '1.5px solid var(--accent)'
                    : '1px solid var(--line)',
                }}
              >
                <div className="text-[13.5px] font-bold">{item.title}</div>
                <div className="mt-1 text-[11.5px]" style={{ color: 'var(--muted)' }}>
                  {item.desc}
                </div>
              </button>
            )
          })}
        </div>

        {draft.tunnel.provider === 'cloudflare' && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                cloudflared 路径
              </label>
              <input
                value={draft.tunnel.cloudflare.binary_path}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    tunnel: {
                      ...draft.tunnel,
                      cloudflare: { ...draft.tunnel.cloudflare, binary_path: e.target.value },
                    },
                  })
                }
                className="neko-input w-full"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                隧道模式
              </label>
              <select
                value={draft.tunnel.cloudflare.mode}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    tunnel: {
                      ...draft.tunnel,
                      cloudflare: { ...draft.tunnel.cloudflare, mode: e.target.value },
                    },
                  })
                }
                className="neko-select w-full"
              >
                <option value="quick">Quick Tunnel (免登录临时域名)</option>
                <option value="named">Named Tunnel (固定自有域名)</option>
              </select>
            </div>
            {draft.tunnel.cloudflare.mode === 'named' && (
              <>
                <div>
                  <label className="mb-1 block text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                    Tunnel 名称
                  </label>
                  <input
                    value={draft.tunnel.cloudflare.tunnel_name}
                    onChange={(e) =>
                      setDraft({
                        ...draft,
                        tunnel: {
                          ...draft.tunnel,
                          cloudflare: { ...draft.tunnel.cloudflare, tunnel_name: e.target.value },
                        },
                      })
                    }
                    placeholder="my-local-mcp"
                    className="neko-input w-full"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                    绑定域名
                  </label>
                  <input
                    value={draft.tunnel.cloudflare.hostname}
                    onChange={(e) =>
                      setDraft({
                        ...draft,
                        tunnel: {
                          ...draft.tunnel,
                          cloudflare: { ...draft.tunnel.cloudflare, hostname: e.target.value },
                        },
                      })
                    }
                    placeholder="mcp.yourdomain.com"
                    className="neko-input w-full"
                  />
                </div>
              </>
            )}
          </div>
        )}

        {draft.tunnel.provider === 'frp' && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                frpc 路径
              </label>
              <input
                value={draft.tunnel.frp.binary_path}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    tunnel: {
                      ...draft.tunnel,
                      frp: { ...draft.tunnel.frp, binary_path: e.target.value },
                    },
                  })
                }
                className="neko-input w-full"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-semibold" style={{ color: 'var(--muted)' }}>
                frpc 配置文件
              </label>
              <input
                value={draft.tunnel.frp.config_path}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    tunnel: {
                      ...draft.tunnel,
                      frp: { ...draft.tunnel.frp, config_path: e.target.value },
                    },
                  })
                }
                className="neko-input w-full"
              />
            </div>
          </div>
        )}
      </div>

      {/* Tunnel Logs */}
      <div className="neko-card">
        <div className="mb-2 flex items-center justify-between text-xs font-bold">
          <span>隧道进程日志</span>
          {tunnelStatus.last_error && (
            <span style={{ color: 'var(--bad)' }}>{tunnelStatus.last_error}</span>
          )}
        </div>
        <div
          className="neko-subbox mono h-36 overflow-y-auto p-3 text-[11px] space-y-1"
          style={{ color: 'var(--muted)' }}
        >
          {tunnelStatus.logs.length === 0 ? (
            <div>隧道未启动...</div>
          ) : (
            tunnelStatus.logs.map((line, i) => (
              <div key={i} className="break-all">
                {line}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
