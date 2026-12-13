import { useState } from 'react'
import { AlertTriangle, Copy, Globe, Play, Save, Square } from 'lucide-react'
import type { AppConfig, TunnelStatus } from '../types'
import { backend } from '../wailsBridge'

interface Props {
  config: AppConfig
  tunnelStatus: TunnelStatus
  onSaveConfig: (cfg: AppConfig) => Promise<void>
  onNotify: (type: 'ok' | 'err', text: string) => void
}

export default function Tunnel({ config, tunnelStatus, onSaveConfig, onNotify }: Props) {
  const [draft, setDraft] = useState<AppConfig>(() => JSON.parse(JSON.stringify(config)))
  const [busy, setBusy] = useState(false)

  const handleSave = async () => {
    setBusy(true)
    try {
      await onSaveConfig(draft)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBusy(false)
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

      {/* External Tunnel Public Base URL (cpolar / ngrok / custom reverse proxy) */}
      <div className="neko-card space-y-2.5">
        <div>
          <h2 className="m-0 text-[13.5px] font-bold">外部隧道公网地址（适配 cpolar / ngrok / 自建反代）</h2>
          <p className="m-0 mt-0.5 text-[11.5px]" style={{ color: 'var(--muted)' }}>
            使用外部内网穿透或反向代理时，可在此填写公网 HTTPS 根地址（不要带 /mcp），OAuth 自动发现与授权回调将固定使用该域名并放行 Host 校验；留空时仅在收到外部请求时按 Host / 代理头动态识别（不会主动扫描本机隧道进程）。
          </p>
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
