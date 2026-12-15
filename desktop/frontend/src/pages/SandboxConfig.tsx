import { useState } from 'react'
import { createPortal } from 'react-dom'
import {
  AlertTriangle,
  AppWindow,
  Cpu,
  FolderOpen,
  FolderPlus,
  Globe,
  Loader2,
  Monitor,
  Plus,
  Save,
  Search,
  ShieldAlert,
  Terminal,
  Trash2,
  X,
  Zap,
} from 'lucide-react'
import type { AppConfig, BrowserModuleConfig, DiscoveredWindow } from '../types'
import { backend } from '../wailsBridge'
import NekoSelect from '../components/NekoSelect'
import ConfirmModal, { type ConfirmModalState } from '../components/ConfirmModal'

interface Props {
  config: AppConfig
  onSave: (cfg: AppConfig) => Promise<void>
  onNotify: (type: 'ok' | 'err', text: string) => void
}

function PillSwitch({
  checked,
  onChange,
  label,
}: {
  checked: boolean
  onChange: (next: boolean) => void
  label: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className="neko-switch"
    >
      <span />
    </button>
  )
}

export default function SandboxConfig({ config, onSave, onNotify }: Props) {
  const [draft, setDraft] = useState<AppConfig>(() => JSON.parse(JSON.stringify(config)))
  const [saving, setSaving] = useState(false)
  const [showTurboModal, setShowTurboModal] = useState(false)
  const [turboAck, setTurboAck] = useState(false)

  const [newRootAlias, setNewRootAlias] = useState('')
  const [newCmdId, setNewCmdId] = useState('')
  const [newCmdExe, setNewCmdExe] = useState('')
  const [newCmdSubs, setNewCmdSubs] = useState('')
  const [newBlockedPattern, setNewBlockedPattern] = useState('')
  const [newAppAlias, setNewAppAlias] = useState('')
  const [newAllowedDomain, setNewAllowedDomain] = useState('')
  const [newDeniedDomain, setNewDeniedDomain] = useState('')
  const [newOrigin, setNewOrigin] = useState('')
  const [discoveredWins, setDiscoveredWins] = useState<DiscoveredWindow[]>([])
  const [scanningWins, setScanningWins] = useState(false)
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)

  const browserCfg: BrowserModuleConfig = {
    enabled: false,
    mode: 'managed',
    executable_path: '',
    debug_port: 9222,
    headless: false,
    allow_eval_js: false,
    allowed_domains: [],
    denied_domains: [],
    download_dir: '',
    action_timeout_sec: 20,
    disabled_tools: [],
    ...(draft.modules.browser ?? {}),
  }

  const updateBrowser = (patch: Partial<BrowserModuleConfig>) => {
    setDraft((prev) => ({
      ...prev,
      modules: {
        ...prev.modules,
        browser: {
          enabled: false,
          mode: 'managed',
          executable_path: '',
          debug_port: 9222,
          headless: false,
          allow_eval_js: false,
          allowed_domains: [],
          denied_domains: [],
          download_dir: '',
          action_timeout_sec: 20,
          disabled_tools: [],
          ...(prev.modules.browser ?? {}),
          ...patch,
        },
      },
    }))
  }

  const pickBrowserExe = async () => {
    try {
      const exe = await backend.pickExecutableFile()
      if (!exe) return
      updateBrowser({ executable_path: exe })
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const pickBrowserDownloadDir = async () => {
    try {
      const dir = await backend.pickWorkspaceDirectory()
      if (!dir) return
      updateBrowser({ download_dir: dir })
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const addBrowserDomain = (kind: 'allowed' | 'denied') => {
    const raw = (kind === 'allowed' ? newAllowedDomain : newDeniedDomain).trim().toLowerCase()
    if (!raw) return
    const key = kind === 'allowed' ? 'allowed_domains' : 'denied_domains'
    const current = browserCfg[key] ?? []
    if (!current.includes(raw)) {
      updateBrowser({ [key]: [...current, raw] })
    }
    if (kind === 'allowed') setNewAllowedDomain('')
    else setNewDeniedDomain('')
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      await onSave(draft)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setSaving(false)
    }
  }

  const pickAndAddWorkspace = async () => {
    try {
      const dir = await backend.pickWorkspaceDirectory()
      if (!dir) return
      const alias =
        newRootAlias.trim() ||
        `ws_${Object.keys(draft.modules.filesystem.allowed_roots).length + 1}`
      setDraft({
        ...draft,
        modules: {
          ...draft.modules,
          filesystem: {
            ...draft.modules.filesystem,
            allowed_roots: {
              ...draft.modules.filesystem.allowed_roots,
              [alias]: dir,
            },
          },
        },
      })
      setNewRootAlias('')
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const removeWorkspace = (alias: string) => {
    const dir = draft.modules.filesystem.allowed_roots[alias] || ''
    setConfirmState({
      title: `确认移除工作区目录「${alias}」？`,
      description: '移除后需点击「保存并重启生效」才会应用到文件沙箱策略中。',
      detail: dir ? `${alias} → ${dir}` : alias,
      confirmLabel: '确认移除',
      tone: 'danger',
      onConfirm: () => {
        setDraft((prev) => {
          const next = { ...prev.modules.filesystem.allowed_roots }
          delete next[alias]
          return {
            ...prev,
            modules: {
              ...prev.modules,
              filesystem: { ...prev.modules.filesystem, allowed_roots: next },
            },
          }
        })
      },
    })
  }

  const addCommandRule = () => {
    const id = newCmdId.trim()
    const exe = newCmdExe.trim()
    if (!id || !exe) {
      onNotify('err', '请填写规则 ID 与可执行程序名')
      return
    }
    const subs = newCmdSubs
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    setDraft({
      ...draft,
      modules: {
        ...draft.modules,
        terminal: {
          ...draft.modules.terminal,
          commands: {
            ...draft.modules.terminal.commands,
            [id]: {
              executable: exe,
              description: `${exe} 白名单规则`,
              allowed_subcommands: subs,
              denied_flags: ['-c', '--exec-path'],
              max_timeout_sec: 30,
            },
          },
        },
      },
    })
    setNewCmdId('')
    setNewCmdExe('')
    setNewCmdSubs('')
  }

  const removeCommandRule = (id: string) => {
    const exe = draft.modules.terminal.commands[id]?.executable || ''
    setConfirmState({
      title: `确认移除终端命令规则「${id}」？`,
      description: '移除后智能体将无法通过 term_exec 调用该命令规则（需点击「保存并重启生效」）。',
      detail: exe ? `${id} → ${exe}` : id,
      confirmLabel: '确认移除',
      tone: 'danger',
      onConfirm: () => {
        setDraft((prev) => {
          const next = { ...prev.modules.terminal.commands }
          delete next[id]
          return {
            ...prev,
            modules: { ...prev.modules, terminal: { ...prev.modules.terminal, commands: next } },
          }
        })
      },
    })
  }

  const scanWindows = async () => {
    setScanningWins(true)
    try {
      const wins = await backend.discoverWindows()
      setDiscoveredWins(wins)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setScanningWins(false)
    }
  }

  const addWindowRule = (procName: string) => {
    const exists = draft.modules.gui.allowed_windows.some(
      (w) => w.process_name.toLowerCase() === procName.toLowerCase(),
    )
    if (exists) return
    setDraft({
      ...draft,
      modules: {
        ...draft.modules,
        gui: {
          ...draft.modules.gui,
          allowed_windows: [
            ...draft.modules.gui.allowed_windows,
            { process_name: procName, title_regex: '.*' },
          ],
        },
      },
    })
  }

  const removeWindowRule = (idx: number) => {
    const target = draft.modules.gui.allowed_windows[idx]
    setConfirmState({
      title: '确认移除 GUI 窗口白名单规则？',
      description: '移除后智能体将无法对该进程窗口进行截图或键鼠操控（需点击「保存并重启生效」）。',
      detail: target ? `${target.process_name} (${target.title_regex || '.*'})` : undefined,
      confirmLabel: '确认移除',
      tone: 'danger',
      onConfirm: () => {
        setDraft((prev) => ({
          ...prev,
          modules: {
            ...prev.modules,
            gui: {
              ...prev.modules.gui,
              allowed_windows: prev.modules.gui.allowed_windows.filter((_, i) => i !== idx),
            },
          },
        }))
      },
    })
  }

  const pickAndAddApp = async () => {
    try {
      const exe = await backend.pickExecutableFile()
      if (!exe) return
      const fallback = exe.split(/[\\/]/).pop()?.replace(/\.exe$/i, '').toLowerCase() || 'app'
      const alias = newAppAlias.trim() || fallback
      setDraft({
        ...draft,
        modules: {
          ...draft.modules,
          system: {
            ...draft.modules.system,
            allowed_apps: {
              ...draft.modules.system.allowed_apps,
              [alias]: {
                executable: exe,
                allow_args: false,
                allow_elevate: false,
                description: alias,
              },
            },
          },
        },
      })
      setNewAppAlias('')
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const removeAppAlias = (alias: string) => {
    const exe = draft.modules.system.allowed_apps[alias]?.executable || ''
    setConfirmState({
      title: `确认移除允许应用「${alias}」？`,
      description: '移除后将不再允许通过此别名启动该应用程序（需点击「保存并重启生效」）。',
      detail: exe ? `${alias} → ${exe}` : alias,
      confirmLabel: '确认移除',
      tone: 'danger',
      onConfirm: () => {
        setDraft((prev) => {
          const next = { ...prev.modules.system.allowed_apps }
          delete next[alias]
          return {
            ...prev,
            modules: { ...prev.modules, system: { ...prev.modules.system, allowed_apps: next } },
          }
        })
      },
    })
  }

  const addOrigin = () => {
    const val = newOrigin.trim()
    if (!val || draft.server.cors_allowed_origins.includes(val)) return
    setDraft({
      ...draft,
      server: {
        ...draft.server,
        cors_allowed_origins: [...draft.server.cors_allowed_origins, val],
      },
    })
    setNewOrigin('')
  }

  return (
    <div className="space-y-4 pb-6">
      {/* Heading */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">沙箱策略与功能开关</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            按需开放各项本机能力，未开启的模块不会向智能体暴露；默认处于严格沙箱保护。
          </p>
        </div>
        <button
          disabled={saving}
          onClick={handleSave}
          className="neko-btn neko-btn-primary"
        >
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
          {saving ? '保存中...' : '保存并重启生效'}
        </button>
      </div>

      {/* Turbo Mode High-Risk Toggle Card */}
      <section
        id="tour-sandbox-turbo"
        className="neko-card space-y-2.5"
        style={
          draft.server.turbo_mode
            ? {
                background: 'var(--bad-soft)',
                borderColor: 'rgba(220, 53, 69, 0.45)',
              }
            : {
                borderColor: 'rgba(217, 119, 6, 0.3)',
              }
        }
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-9 w-9 items-center justify-center rounded-xl shrink-0"
              style={{
                background: draft.server.turbo_mode ? 'var(--bad-soft)' : 'var(--warn-soft)',
                color: draft.server.turbo_mode ? 'var(--bad)' : 'var(--warn)',
              }}
            >
              <Zap className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="m-0 text-[14px] font-extrabold">Turbo 无限制模式</h2>
                <span
                  className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                  style={{
                    background: draft.server.turbo_mode ? 'var(--bad-soft)' : 'var(--good-soft)',
                    color: draft.server.turbo_mode ? 'var(--bad)' : 'var(--good)',
                  }}
                >
                  {draft.server.turbo_mode ? '高风险 · 已解除沙箱限制' : '当前：严格沙箱保护'}
                </span>
              </div>
              <div className="text-[11.5px] mt-0.5" style={{ color: 'var(--muted)' }}>
                解除目录、命令、窗口与应用白名单限制，开放自由终端、全屏截屏与剪贴板读写；鉴权、审计日志与快捷键急停始终有效。
              </div>
            </div>
          </div>

          <PillSwitch
            label="切换 Turbo 无限制模式"
            checked={Boolean(draft.server.turbo_mode)}
            onChange={(checked) => {
              if (checked) {
                setTurboAck(false)
                setShowTurboModal(true)
              } else {
                setDraft({
                  ...draft,
                  server: { ...draft.server, turbo_mode: false },
                })
                onNotify('ok', '已切回严格沙箱模式，请点击「保存并重启生效」')
              }
            }}
          />
        </div>
      </section>

      {/* 1. Filesystem */}
      <section id="tour-sandbox-modules" className="neko-card space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <FolderOpen className="h-4 w-4" />
            </div>
            <div>
              <h2 className="m-0 text-[13.5px] font-bold">文件系统</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                仅允许访问下方授权的工作区目录，防止越权读写与路径逃逸
              </div>
            </div>
          </div>
          <PillSwitch
            label="启用文件系统模块"
            checked={draft.modules.filesystem.enabled}
            onChange={(checked) =>
              setDraft({
                ...draft,
                modules: {
                  ...draft.modules,
                  filesystem: { ...draft.modules.filesystem, enabled: checked },
                },
              })
            }
          />
        </div>

        <div className="space-y-1.5">
          {Object.entries(draft.modules.filesystem.allowed_roots).map(([alias, dir]) => (
            <div
              key={alias}
              className="neko-subbox flex items-center justify-between px-3 py-2 text-xs"
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <span
                  className="mono rounded-md px-2 py-0.5 font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  {alias}
                </span>
                <span className="mono truncate">{dir}</span>
              </div>
              <button
                onClick={() => removeWorkspace(alias)}
                className="p-1 opacity-60 hover:opacity-100"
                style={{ color: 'var(--bad)' }}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            value={newRootAlias}
            onChange={(e) => setNewRootAlias(e.target.value)}
            placeholder="逻辑别名 (如 docs)"
            className="neko-input w-40"
          />
          <button onClick={pickAndAddWorkspace} className="neko-btn neko-btn-soft">
            <FolderPlus className="h-3.5 w-3.5" /> 选择本地目录
          </button>
          <div
            className="ml-auto flex items-center gap-2 text-xs"
            style={{ color: 'var(--muted)' }}
            data-tooltip-title="删除保护（软删除）"
            data-tooltip="删除工作区文件时默认移入 .mcp_trash 回收站，可在「实时审计 → 回收站」一键还原。"
          >
            <span className="neko-tip-hint">删除时移入回收站</span>
            <PillSwitch
              label="软删除"
              checked={draft.modules.filesystem.soft_delete}
              onChange={(checked) =>
                setDraft({
                  ...draft,
                  modules: {
                    ...draft.modules,
                    filesystem: { ...draft.modules.filesystem, soft_delete: checked },
                  },
                })
              }
            />
          </div>
        </div>
      </section>

      {/* 2. Terminal */}
      <section className="neko-card space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
            >
              <Terminal className="h-4 w-4" />
            </div>
            <div>
              <h2 className="m-0 text-[13.5px] font-bold">终端命令</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                仅允许执行白名单内的命令与子命令，并自动回收超时子进程
              </div>
            </div>
          </div>
          <PillSwitch
            label="启用终端命令模块"
            checked={draft.modules.terminal.enabled}
            onChange={(checked) =>
              setDraft({
                ...draft,
                modules: {
                  ...draft.modules,
                  terminal: { ...draft.modules.terminal, enabled: checked },
                },
              })
            }
          />
        </div>

        <div className="space-y-1.5">
          {Object.entries(draft.modules.terminal.commands).map(([id, rule]) => (
            <div
              key={id}
              className="neko-subbox flex items-center justify-between px-3 py-2 text-xs"
            >
              <div>
                <div className="flex items-center gap-2">
                  <span className="mono font-bold" style={{ color: 'var(--accent)' }}>
                    {id}
                  </span>
                  <span style={{ color: 'var(--muted)' }}>→ {rule.executable}</span>
                  <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                    ({rule.max_timeout_sec}s)
                  </span>
                </div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  允许子命令: {rule.allowed_subcommands?.join(', ') || '不限(禁止 Shell 元字符)'}
                </div>
              </div>
              <button
                onClick={() => removeCommandRule(id)}
                className="p-1 opacity-60 hover:opacity-100"
                style={{ color: 'var(--bad)' }}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap gap-2">
          <input
            value={newCmdId}
            onChange={(e) => setNewCmdId(e.target.value)}
            placeholder="规则 ID"
            className="neko-input w-32"
          />
          <input
            value={newCmdExe}
            onChange={(e) => setNewCmdExe(e.target.value)}
            placeholder="可执行名 (如 git)"
            className="neko-input w-36"
          />
          <input
            value={newCmdSubs}
            onChange={(e) => setNewCmdSubs(e.target.value)}
            placeholder="允许子命令 (逗号分隔)"
            className="neko-input flex-1 min-w-[160px]"
          />
          <button onClick={addCommandRule} className="neko-btn neko-btn-soft">
            <Plus className="h-3.5 w-3.5" /> 添加
          </button>
        </div>

        {/* High-risk Command Interception (Applies even in Turbo Mode) */}
        <div
          className="neko-subbox space-y-2.5 p-3 text-xs"
          style={{
            borderColor:
              (draft.modules.terminal.block_dangerous_commands ?? true)
                ? 'var(--line-strong)'
                : 'rgba(220, 53, 69, 0.35)',
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <ShieldAlert
                className="h-4 w-4 shrink-0"
                style={{
                  color:
                    (draft.modules.terminal.block_dangerous_commands ?? true)
                      ? 'var(--warn)'
                      : 'var(--bad)',
                }}
              />
              <div>
                <div className="font-bold">高危指令拦截（Turbo 模式同样生效）</div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  默认拦截磁盘格式化、系统目录强删、关机重启、关闭安全防护、远程脚本执行及强杀本程序等高危命令
                </div>
              </div>
            </div>
            <PillSwitch
              label="启用高危指令拦截"
              checked={draft.modules.terminal.block_dangerous_commands ?? true}
              onChange={(checked) =>
                setDraft({
                  ...draft,
                  modules: {
                    ...draft.modules,
                    terminal: { ...draft.modules.terminal, block_dangerous_commands: checked },
                  },
                })
              }
            />
          </div>

          <div className="space-y-1.5">
            <div className="text-[11px] font-semibold" style={{ color: 'var(--muted)' }}>
              自定义额外拦截规则（关键词或正则表达式，不区分大小写）
            </div>
            {(draft.modules.terminal.custom_blocked_patterns ?? []).length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {(draft.modules.terminal.custom_blocked_patterns ?? []).map((pat, idx) => (
                  <span
                    key={`${pat}-${idx}`}
                    className="mono inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                    style={{
                      background: 'var(--bad-soft)',
                      color: 'var(--bad)',
                      border: '1px solid rgba(220, 53, 69, 0.25)',
                    }}
                  >
                    <span>{pat}</span>
                    <button
                      type="button"
                      onClick={() =>
                        setConfirmState({
                          title: '确认移除自定义高危拦截词？',
                          description: '移除后匹配该关键词或正则的命令将不再被额外拦截（需点击「保存并重启生效」）。',
                          detail: pat,
                          confirmLabel: '确认移除',
                          tone: 'warn',
                          onConfirm: () => {
                            setDraft((prev) => ({
                              ...prev,
                              modules: {
                                ...prev.modules,
                                terminal: {
                                  ...prev.modules.terminal,
                                  custom_blocked_patterns: (
                                    prev.modules.terminal.custom_blocked_patterns ?? []
                                  ).filter((_, i) => i !== idx),
                                },
                              },
                            }))
                          },
                        })
                      }
                      className="opacity-70 hover:opacity-100"
                      data-tooltip="移除规则"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))}
              </div>
            )}
            <div className="flex flex-wrap gap-2">
              <input
                value={newBlockedPattern}
                onChange={(e) => setNewBlockedPattern(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    const pat = newBlockedPattern.trim()
                    if (!pat) return
                    const current = draft.modules.terminal.custom_blocked_patterns ?? []
                    if (current.includes(pat)) {
                      setNewBlockedPattern('')
                      return
                    }
                    setDraft({
                      ...draft,
                      modules: {
                        ...draft.modules,
                        terminal: {
                          ...draft.modules.terminal,
                          custom_blocked_patterns: [...current, pat],
                        },
                      },
                    })
                    setNewBlockedPattern('')
                  }
                }}
                placeholder="例如: drop\s+database 或 git\s+push\s+--force"
                className="neko-input mono flex-1 min-w-[200px]"
              />
              <button
                type="button"
                onClick={() => {
                  const pat = newBlockedPattern.trim()
                  if (!pat) return
                  const current = draft.modules.terminal.custom_blocked_patterns ?? []
                  if (current.includes(pat)) {
                    setNewBlockedPattern('')
                    return
                  }
                  setDraft({
                    ...draft,
                    modules: {
                      ...draft.modules,
                      terminal: {
                        ...draft.modules.terminal,
                        custom_blocked_patterns: [...current, pat],
                      },
                    },
                  })
                  setNewBlockedPattern('')
                }}
                className="neko-btn neko-btn-soft"
              >
                <Plus className="h-3.5 w-3.5" /> 添加拦截词
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* 3. Desktop GUI */}
      <section className="neko-card space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent-2)' }}
            >
              <Monitor className="h-4 w-4" />
            </div>
            <div>
              <h2 className="m-0 text-[13.5px] font-bold">桌面界面操控</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                仅允许操作下方白名单窗口，支持画面识别、控件读取与危险热键拦截
              </div>
            </div>
          </div>
          <PillSwitch
            label="启用桌面 GUI 模块"
            checked={draft.modules.gui.enabled}
            onChange={(checked) =>
              setDraft({
                ...draft,
                modules: {
                  ...draft.modules,
                  gui: { ...draft.modules.gui, enabled: checked },
                },
              })
            }
          />
        </div>

        <div className="space-y-1.5">
          {draft.modules.gui.allowed_windows.map((w, idx) => (
            <div
              key={`${w.process_name}-${idx}`}
              className="neko-subbox flex items-center justify-between px-3 py-2 text-xs"
            >
              <div className="flex items-center gap-2.5">
                <AppWindow className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                <span className="mono font-bold">{w.process_name}</span>
                <span style={{ color: 'var(--muted)' }}>正则: {w.title_regex}</span>
              </div>
              <button
                onClick={() => removeWindowRule(idx)}
                className="p-1 opacity-60 hover:opacity-100"
                style={{ color: 'var(--bad)' }}
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <button
            disabled={scanningWins}
            onClick={scanWindows}
            className="neko-btn neko-btn-soft"
          >
            {scanningWins ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Search className="h-3.5 w-3.5" />}
            {scanningWins ? '扫描中...' : '扫描当前窗口并加白'}
          </button>
          <div className="ml-auto flex flex-wrap items-center gap-4 text-xs" style={{ color: 'var(--muted)' }}>
            <div
              className="flex items-center gap-2"
              data-tooltip-title="后台静默操控"
              data-tooltip={"• 默认在后台截屏并向目标窗口发送键鼠指令\n• 不抢占当前焦点，也不移动主机鼠标光标\n注：极少数直连输入的程序可按需单次切换回前台操控"}
            >
              <span className="neko-tip-hint">默认后台静默操控</span>
              <PillSwitch
                label="默认后台静默操控"
                checked={Boolean(draft.modules.gui.default_background_mode)}
                onChange={(checked) =>
                  setDraft({
                    ...draft,
                    modules: {
                      ...draft.modules,
                      gui: { ...draft.modules.gui, default_background_mode: checked },
                    },
                  })
                }
              />
            </div>
            <div
              className="flex items-center gap-2"
              data-tooltip-title="操控时屏幕提醒"
              data-tooltip={"• 操控桌面时在屏幕四周显示流光边框与顶部状态条\n• 同步呈现点击波纹，不抢焦点、不影响操作且截屏自动隐藏\n注：数秒无操作后自动平滑淡出"}
            >
              <span className="neko-tip-hint">操控时屏幕提醒</span>
              <PillSwitch
                label="操控时屏幕提醒"
                checked={draft.modules.gui.show_control_indicator ?? true}
                onChange={(checked) =>
                  setDraft({
                    ...draft,
                    modules: {
                      ...draft.modules,
                      gui: { ...draft.modules.gui, show_control_indicator: checked },
                    },
                  })
                }
              />
            </div>
            <div
              className="flex items-center gap-2"
              data-tooltip-title="纯文本剪贴板权限"
              data-tooltip="允许智能体读取或写入系统纯文本剪贴板（无长度限制，不读取图片或文件）。"
            >
              <span className="neko-tip-hint">允许剪贴板读写</span>
              <PillSwitch
                label="剪贴板权限"
                checked={draft.modules.gui.allow_clipboard}
                onChange={(checked) =>
                  setDraft({
                    ...draft,
                    modules: {
                      ...draft.modules,
                      gui: { ...draft.modules.gui, allow_clipboard: checked },
                    },
                  })
                }
              />
            </div>
          </div>
        </div>

        {discoveredWins.length > 0 && (
          <div className="neko-subbox max-h-36 overflow-y-auto p-2 space-y-1">
            {discoveredWins.map((w) => (
              <div
                key={w.window_id}
                className="flex items-center justify-between rounded-lg px-2.5 py-1.5 text-xs"
              >
                <div className="truncate pr-3">
                  <span className="mono font-bold" style={{ color: 'var(--accent)' }}>
                    {w.process_name}
                  </span>
                  <span className="ml-2" style={{ color: 'var(--muted)' }}>
                    {w.title}
                  </span>
                </div>
                <button
                  onClick={() => addWindowRule(w.process_name)}
                  className="neko-btn neko-btn-primary py-0.5 px-2 text-[11px] shrink-0"
                >
                  + 加白
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* 4. System & App */}
      <section className="neko-card space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
            >
              <Cpu className="h-4 w-4" />
            </div>
            <div>
              <h2 className="m-0 text-[13.5px] font-bold">系统与应用管理</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                按白名单启停应用、追踪受管进程防止误杀，并提供脱敏系统状态
              </div>
            </div>
          </div>
          <PillSwitch
            label="启用系统与应用模块"
            checked={draft.modules.system.enabled}
            onChange={(checked) =>
              setDraft({
                ...draft,
                modules: {
                  ...draft.modules,
                  system: { ...draft.modules.system, enabled: checked },
                },
              })
            }
          />
        </div>

        <div className="neko-subbox flex items-center justify-between gap-4 px-3.5 py-2.5 text-xs">
          <div>
            <div className="font-semibold">允许以管理员权限启动应用</div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              开启后智能体可请求提权启动应用：当前处于管理员模式时静默直开，普通权限下会弹出本机 UAC 确认框
            </div>
          </div>
          <PillSwitch
            label="允许以管理员权限启动应用"
            checked={Boolean(draft.modules.system.allow_elevated_launch)}
            onChange={(checked) =>
              setDraft({
                ...draft,
                modules: {
                  ...draft.modules,
                  system: { ...draft.modules.system, allow_elevated_launch: checked },
                },
              })
            }
          />
        </div>

        <div className="neko-subbox flex items-center justify-between gap-4 px-3.5 py-2.5 text-xs">
          <div>
            <div className="font-semibold">允许智能体受控重启引擎</div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              默认关闭；开启后允许智能体触发引擎重启并由客户端自动拉起，普通关闭指令始终禁止结束 NekoPilot 自身
            </div>
          </div>
          <PillSwitch
            label="允许智能体受控重启引擎"
            checked={Boolean(draft.modules.system.allow_engine_restart)}
            onChange={(checked) =>
              setDraft({
                ...draft,
                modules: {
                  ...draft.modules,
                  system: { ...draft.modules.system, allow_engine_restart: checked },
                },
              })
            }
          />
        </div>

        <div className="space-y-1.5">
          {Object.entries(draft.modules.system.allowed_apps).map(([alias, app]) => (
            <div
              key={alias}
              className="neko-subbox flex items-center justify-between gap-2 px-3 py-2 text-xs"
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <span
                  className="mono rounded-md px-2 py-0.5 font-bold shrink-0"
                  style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                >
                  {alias}
                </span>
                <span className="mono truncate">{app.executable}</span>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  onClick={() =>
                    setDraft({
                      ...draft,
                      modules: {
                        ...draft.modules,
                        system: {
                          ...draft.modules.system,
                          allowed_apps: {
                            ...draft.modules.system.allowed_apps,
                            [alias]: { ...app, allow_elevate: !app.allow_elevate },
                          },
                        },
                      },
                    })
                  }
                  className="rounded-full px-2 py-0.5 text-[10.5px] font-bold transition"
                  style={{
                    background: app.allow_elevate ? 'var(--accent-soft)' : 'var(--surface-soft)',
                    color: app.allow_elevate ? 'var(--accent)' : 'var(--muted)',
                    border: '1px solid var(--line)',
                  }}
                  data-tooltip-title="单应用提权授权"
                  data-tooltip="仅允许此应用在请求管理员权限时提权启动，无需开启上方的全局提权开关。"
                >
                  {app.allow_elevate ? '已允许提权' : '禁止提权'}
                </button>
                <button
                  onClick={() => removeAppAlias(alias)}
                  className="p-1 opacity-60 hover:opacity-100"
                  style={{ color: 'var(--bad)' }}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            value={newAppAlias}
            onChange={(e) => setNewAppAlias(e.target.value)}
            placeholder="应用别名 (如 calc)"
            className="neko-input w-40"
          />
          <button onClick={pickAndAddApp} className="neko-btn neko-btn-soft">
            <Plus className="h-3.5 w-3.5" /> 选择 .exe 加入允许应用
          </button>
        </div>
      </section>

      {/* 5. Browser Automation (Native CDP) */}
      <section className="neko-card space-y-3">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl shrink-0"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <Globe className="h-4 w-4" />
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="m-0 text-[13.5px] font-bold">浏览器操控 (Browser / Native CDP)</h2>
                <span
                  className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  @eN 语义快照 · 12 工具
                </span>
              </div>
              <div className="text-[11.5px] mt-0.5" style={{ color: 'var(--muted)' }}>
                零额外依赖原生 CDP 驱动本机 Edge/Chrome/Brave，支持 @eN 语义点击、填表、后台截屏、文件直传与控制台排障；永久禁止访问 127.0.0.1:8766 管理面。
              </div>
            </div>
          </div>
          <PillSwitch
            label="启用浏览器操控模块"
            checked={Boolean(browserCfg.enabled)}
            onChange={(checked) => updateBrowser({ enabled: checked })}
          />
        </div>

        <div className="neko-subbox flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <div className="flex items-center gap-2">
              <span className="font-semibold" style={{ color: 'var(--muted)' }}>
                运行模式
              </span>
              <NekoSelect<string>
                value={browserCfg.mode === 'attach' ? 'attach' : 'managed'}
                onChange={(val) => updateBrowser({ mode: val })}
                ariaLabel="浏览器运行模式"
                style={{ minWidth: 210 }}
                options={[
                  { value: 'managed', label: '独立托管实例 (.cache/browser_profile)', badge: '推荐' },
                  { value: 'attach', label: '接管本机已开启调试端口的浏览器' },
                ]}
              />
            </div>

            <div className="flex items-center gap-1.5">
              <span style={{ color: 'var(--muted)' }}>CDP 端口</span>
              <input
                type="number"
                min={1024}
                max={65535}
                value={browserCfg.debug_port}
                onChange={(e) => {
                  const v = Number(e.target.value)
                  if (!Number.isNaN(v)) updateBrowser({ debug_port: v })
                }}
                className="neko-input mono w-24 py-1 text-xs"
              />
            </div>

            <div className="flex items-center gap-1.5">
              <span style={{ color: 'var(--muted)' }}>超时(秒)</span>
              <input
                type="number"
                min={3}
                max={120}
                value={browserCfg.action_timeout_sec}
                onChange={(e) => {
                  const v = Number(e.target.value)
                  if (!Number.isNaN(v)) updateBrowser({ action_timeout_sec: v })
                }}
                className="neko-input mono w-20 py-1 text-xs"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-4">
            <div
              className="flex items-center gap-2"
              data-tooltip-title="无头模式 (Headless)"
              data-tooltip="仅在独立托管模式下生效：不弹出可见浏览器窗口，全程后台运行。"
            >
              <span className="neko-tip-hint" style={{ color: 'var(--muted)' }}>
                无头后台运行
              </span>
              <PillSwitch
                label="浏览器无头运行"
                checked={Boolean(browserCfg.headless)}
                onChange={(checked) => updateBrowser({ headless: checked })}
              />
            </div>

            <div
              className="flex items-center gap-2"
              data-tooltip-title="允许执行页面 JavaScript"
              data-tooltip="开启后允许智能体调用 browser_eval_js 在当前标签页运行自定义 JS 表达式（Turbo 模式自动开放）。"
            >
              <span className="neko-tip-hint" style={{ color: 'var(--muted)' }}>
                允许 eval_js
              </span>
              <PillSwitch
                label="允许 browser_eval_js"
                checked={Boolean(browserCfg.allow_eval_js)}
                onChange={(checked) => updateBrowser({ allow_eval_js: checked })}
              />
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2 text-xs">
          <div className="space-y-1">
            <div className="font-semibold text-[11.5px]" style={{ color: 'var(--muted)' }}>
              浏览器可执行文件（留空自动探测 Edge / Chrome / Brave）
            </div>
            <div className="flex gap-1.5">
              <input
                value={browserCfg.executable_path}
                onChange={(e) => updateBrowser({ executable_path: e.target.value })}
                placeholder="自动探测 msedge.exe / chrome.exe"
                className="neko-input mono flex-1 text-xs"
              />
              <button
                type="button"
                onClick={pickBrowserExe}
                className="neko-btn neko-btn-soft px-2.5 text-xs shrink-0"
              >
                选择 .exe
              </button>
            </div>
          </div>

          <div className="space-y-1">
            <div className="font-semibold text-[11.5px]" style={{ color: 'var(--muted)' }}>
              下载隔离目录（留空自动存入 workspace/YYYY-MM-DD/downloads）
            </div>
            <div className="flex gap-1.5">
              <input
                value={browserCfg.download_dir}
                onChange={(e) => updateBrowser({ download_dir: e.target.value })}
                placeholder="默认按当天日期隔离至工作区 downloads"
                className="neko-input mono flex-1 text-xs"
              />
              <button
                type="button"
                onClick={pickBrowserDownloadDir}
                className="neko-btn neko-btn-soft px-2.5 text-xs shrink-0"
              >
                选择目录
              </button>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 text-xs">
          <div className="neko-subbox p-3 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold">严格模式域名白名单 (allowed_domains)</span>
              <span className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
                留空=允许公网 HTTP/HTTPS
              </span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {browserCfg.allowed_domains.length === 0 ? (
                <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  未限制域名（仅拦截非 HTTP/HTTPS 协议、云元数据与 8766 管理面）
                </span>
              ) : (
                browserCfg.allowed_domains.map((dom) => (
                  <span
                    key={dom}
                    className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium mono"
                    style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                  >
                    {dom}
                    <button
                      type="button"
                      onClick={() =>
                        updateBrowser({
                          allowed_domains: browserCfg.allowed_domains.filter((x) => x !== dom),
                        })
                      }
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))
              )}
            </div>
            <div className="flex gap-1.5">
              <input
                value={newAllowedDomain}
                onChange={(e) => setNewAllowedDomain(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && addBrowserDomain('allowed')}
                placeholder="例如 github.com 或 docs.python.org"
                className="neko-input mono flex-1 text-xs"
              />
              <button
                type="button"
                onClick={() => addBrowserDomain('allowed')}
                className="neko-btn neko-btn-soft px-2.5 text-xs"
              >
                添加
              </button>
            </div>
          </div>

          <div className="neko-subbox p-3 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold">域名黑名单 (denied_domains)</span>
              <span className="text-[10.5px]" style={{ color: 'var(--bad)' }}>
                严格 & Turbo 模式均强制拦截
              </span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {browserCfg.denied_domains.length === 0 ? (
                <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  暂无黑名单域名（可添加网银、支付或内部管理后台域名）
                </span>
              ) : (
                browserCfg.denied_domains.map((dom) => (
                  <span
                    key={dom}
                    className="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium mono"
                    style={{ background: 'var(--bad-soft)', color: 'var(--bad)' }}
                  >
                    {dom}
                    <button
                      type="button"
                      onClick={() =>
                        updateBrowser({
                          denied_domains: browserCfg.denied_domains.filter((x) => x !== dom),
                        })
                      }
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </span>
                ))
              )}
            </div>
            <div className="flex gap-1.5">
              <input
                value={newDeniedDomain}
                onChange={(e) => setNewDeniedDomain(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && addBrowserDomain('denied')}
                placeholder="例如 bank.example.com"
                className="neko-input mono flex-1 text-xs"
              />
              <button
                type="button"
                onClick={() => addBrowserDomain('denied')}
                className="neko-btn neko-btn-soft px-2.5 text-xs"
              >
                添加
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* OAuth 2.1 & CORS Allowed Origins */}
      <section className="neko-card space-y-3">
        <div>
          <h2 className="m-0 text-[13.5px] font-bold">OAuth 2.1 授权与 Web 跨域白名单</h2>
          <div className="text-[11.5px] mt-0.5" style={{ color: 'var(--muted)' }}>
            管理远程客户端的 OAuth 授权登录、新设备二次确认及允许跨域访问的网页来源
          </div>
        </div>
        <div className="neko-subbox flex flex-wrap items-center justify-between gap-4 px-3.5 py-2.5 text-xs">
          <div
            className="flex items-center gap-2.5"
            data-tooltip-title="OAuth 2.1 授权"
            data-tooltip="支持标准 OAuth 2.1（PKCE）与自动发现，方便云端 Web 智能体安全连接。"
          >
            <span className="font-semibold neko-tip-hint">启用 OAuth 2.1 授权</span>
            <PillSwitch
              label="启用 OAuth 2.1"
              checked={Boolean(draft.auth.oauth?.enabled)}
              onChange={(checked) =>
                setDraft({
                  ...draft,
                  auth: {
                    ...draft.auth,
                    oauth: { ...draft.auth.oauth, enabled: checked },
                  },
                })
              }
            />
          </div>
          <div
            className="flex items-center gap-2.5"
            data-tooltip-title="动态客户端注册"
            data-tooltip="允许未预配 Client ID 的合规客户端按需自动注册（RFC 7591）。"
          >
            <span className="neko-tip-hint" style={{ color: 'var(--muted)' }}>允许动态客户端注册</span>
            <PillSwitch
              label="允许动态客户端注册"
              checked={Boolean(draft.auth.oauth?.allow_dynamic_registration)}
              onChange={(checked) =>
                setDraft({
                  ...draft,
                  auth: {
                    ...draft.auth,
                    oauth: { ...draft.auth.oauth, allow_dynamic_registration: checked },
                  },
                })
              }
            />
          </div>
          <div
            className="flex items-center gap-2.5"
            data-tooltip-title="新设备本地二次确认"
            data-tooltip="未知设备首次接入时弹出本机确认窗口，放行后自动加入信任设备名单。"
          >
            <span className="font-semibold neko-tip-hint">新设备本地二次确认</span>
            <PillSwitch
              label="新设备本地二次确认"
              checked={draft.auth.device_trust?.enabled ?? true}
              onChange={(checked) =>
                setDraft({
                  ...draft,
                  auth: {
                    ...draft.auth,
                    device_trust: {
                      approval_timeout_sec: draft.auth.device_trust?.approval_timeout_sec ?? 180,
                      store_path:
                        draft.auth.device_trust?.store_path ?? './logs/trusted_devices.json',
                      enabled: checked,
                    },
                  },
                })
              }
            />
          </div>
          <div className="flex items-center gap-2.5">
            <span style={{ color: 'var(--muted)' }}>确认码刷新周期</span>
            <NekoSelect<number>
              value={draft.auth.oauth?.passcode_refresh_interval_sec ?? 60}
              onChange={(val) =>
                setDraft({
                  ...draft,
                  auth: {
                    ...draft.auth,
                    oauth: {
                      ...draft.auth.oauth,
                      passcode_refresh_interval_sec: val,
                    },
                  },
                })
              }
              ariaLabel="授权确认码自动刷新周期"
              style={{ minWidth: 196 }}
              options={[
                { value: 30, label: '每 30 秒刷新', badge: '高频' },
                { value: 60, label: '每 60 秒刷新', badge: '推荐' },
                { value: 120, label: '每 2 分钟刷新' },
                { value: 300, label: '每 5 分钟刷新' },
                { value: 0, label: '关闭自动刷新', badge: '静态码' },
              ]}
            />
          </div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {draft.server.cors_allowed_origins.map((origin) => (
            <span
              key={origin}
              className="neko-subbox inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium"
            >
              <span>{origin}</span>
              <button
                onClick={() =>
                  setConfirmState({
                    title: '确认移除 CORS 允许来源？',
                    description: '移除后来自该域名的浏览器跨域请求将被拒绝（需点击「保存并重启生效」）。',
                    detail: origin,
                    confirmLabel: '确认移除',
                    tone: 'warn',
                    onConfirm: () => {
                      setDraft((prev) => ({
                        ...prev,
                        server: {
                          ...prev.server,
                          cors_allowed_origins: prev.server.cors_allowed_origins.filter(
                            (o) => o !== origin,
                          ),
                        },
                      }))
                    },
                  })
                }
                style={{ color: 'var(--bad)' }}
              >
                ×
              </button>
            </span>
          ))}
        </div>
        <div className="flex gap-2">
          <input
            value={newOrigin}
            onChange={(e) => setNewOrigin(e.target.value)}
            placeholder="例如 https://cloud.dify.ai 或 http://localhost:3000"
            className="neko-input flex-1"
          />
          <button onClick={addOrigin} className="neko-btn neko-btn-soft">
            添加 Origin
          </button>
        </div>
      </section>

      {/* High-Risk Turbo Mode Activation Warning Modal (Portaled to cover right workspace cleanly) */}
      {showTurboModal &&
        createPortal(
          <div
            className="fixed z-50 flex items-center justify-center p-4"
            style={{
              top: 0,
              right: 0,
              bottom: 0,
              left: 'var(--rail)',
              margin: 0,
              background: 'rgba(8, 18, 36, 0.56)',
              backdropFilter: 'blur(6px)',
            }}
          >
            <div
              className="neko-card w-full max-w-lg space-y-4 p-6"
              style={{
                background: 'var(--surface-strong)',
                borderColor: 'rgba(220, 53, 69, 0.55)',
                boxShadow: 'var(--shadow-lg)',
              }}
            >
              <div className="flex items-start gap-3">
                <div
                  className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl"
                  style={{ background: 'var(--bad-soft)', color: 'var(--bad)' }}
                >
                  <AlertTriangle className="h-5 w-5" />
                </div>
                <div>
                  <h3 className="m-0 text-base font-extrabold" style={{ color: 'var(--bad)' }}>
                    高风险警告：即将开启 Turbo 无限制模式
                  </h3>
                  <p className="m-0 mt-1 text-xs" style={{ color: 'var(--muted)' }}>
                    开启后，已授权的 Web 智能体将获得几乎等同于本机当前用户的完整操作权限：
                  </p>
                </div>
              </div>

              <ul className="neko-subbox m-0 list-disc space-y-1.5 px-7 py-3 text-xs leading-relaxed">
                <li>
                  <b>全盘文件访问</b>：可读写、修改、删除电脑上任意目录文件（含敏感配置文件，工作区外删除不可恢复）。
                </li>
                <li>
                  <b>任意 Shell 命令执行</b>：开放 <code className="mono">term_run_shell</code>，可执行任意 PowerShell / CMD 命令与脚本。
                </li>
                <li>
                  <b>全桌面 GUI 操控</b>：开放任意可见/无标题窗口、<code className="mono">window_id=0</code> 全桌面绝对坐标键鼠、全局热键、拖拽、窗口状态管理与剪贴板读写（默认单窗操作仍优先后台静默）。
                </li>
                <li>
                  <b>任意应用启停与浏览器增强</b>：可按任意路径/.lnk/URI 启动程序、开放 <code className="mono">browser_eval_js</code> 并放宽浏览器域名白名单（域名黑名单与 8766 管理面保护始终有效）。
                </li>
              </ul>

              <div
                className="rounded-xl px-3.5 py-2.5 text-xs font-medium"
                style={{
                  background: 'var(--warn-soft)',
                  color: 'var(--warn)',
                  border: '1px solid rgba(217, 119, 6, 0.32)',
                }}
              >
                安全提示：请务必仅授权可信智能体；若开启公网隧道请谨慎防范 Prompt 注入风险。异常时随时按{' '}
                <kbd className="mono font-bold">Ctrl+Alt+Shift+K</kbd> 立即急停锁定！
              </div>

              <label className="flex items-center gap-2.5 text-xs font-semibold cursor-pointer">
                <input
                  type="checkbox"
                  checked={turboAck}
                  onChange={(e) => setTurboAck(e.target.checked)}
                  className="h-4 w-4 accent-rose-600"
                />
                <span>我已充分了解上述高风险后果，自愿开启 Turbo 无限制模式</span>
              </label>

              <div className="flex items-center justify-end gap-2.5 pt-1">
                <button
                  onClick={() => setShowTurboModal(false)}
                  className="neko-btn neko-btn-soft"
                >
                  取消，保持严格沙箱
                </button>
                <button
                  disabled={!turboAck}
                  onClick={() => {
                    setDraft({
                      ...draft,
                      server: { ...draft.server, turbo_mode: true },
                    })
                    setShowTurboModal(false)
                    onNotify('err', '已勾选 Turbo 无限制模式，请点击「保存并重启生效」')
                  }}
                  className="neko-btn neko-btn-danger"
                >
                  <Zap className="h-3.5 w-3.5" />
                  确认开启 Turbo 模式
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

      <ConfirmModal
        state={confirmState}
        onCancel={() => setConfirmState(null)}
        onConfirm={() => {
          confirmState?.onConfirm()
          setConfirmState(null)
        }}
      />
    </div>
  )
}
