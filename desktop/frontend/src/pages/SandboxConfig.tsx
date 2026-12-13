import { useState } from 'react'
import { createPortal } from 'react-dom'
import {
  AlertTriangle,
  AppWindow,
  Cpu,
  FolderOpen,
  FolderPlus,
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
import type { AppConfig, DiscoveredWindow } from '../types'
import { backend } from '../wailsBridge'
import NekoSelect from '../components/NekoSelect'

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
  const [newOrigin, setNewOrigin] = useState('')
  const [discoveredWins, setDiscoveredWins] = useState<DiscoveredWindow[]>([])
  const [scanningWins, setScanningWins] = useState(false)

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
    const next = { ...draft.modules.filesystem.allowed_roots }
    delete next[alias]
    setDraft({
      ...draft,
      modules: {
        ...draft.modules,
        filesystem: { ...draft.modules.filesystem, allowed_roots: next },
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
    const next = { ...draft.modules.terminal.commands }
    delete next[id]
    setDraft({
      ...draft,
      modules: { ...draft.modules, terminal: { ...draft.modules.terminal, commands: next } },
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
    const next = draft.modules.gui.allowed_windows.filter((_, i) => i !== idx)
    setDraft({
      ...draft,
      modules: { ...draft.modules, gui: { ...draft.modules.gui, allowed_windows: next } },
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
    const next = { ...draft.modules.system.allowed_apps }
    delete next[alias]
    setDraft({
      ...draft,
      modules: { ...draft.modules, system: { ...draft.modules.system, allowed_apps: next } },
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
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">沙箱策略与模块按需开关</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            未开启模块不会向智能体暴露任何工具；默认严格沙箱，按需可切换至 Turbo 完全权限模式。
          </p>
        </div>
        <button
          disabled={saving}
          onClick={handleSave}
          className="neko-btn neko-btn-primary"
        >
          <Save className="h-3.5 w-3.5" />
          {saving ? '保存中...' : '保存并重启生效'}
        </button>
      </div>

      {/* Turbo Mode High-Risk Toggle Card */}
      <section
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
                开启后解除工作区目录、命令白名单、窗口白名单与应用别名限制，并新增自由 Shell 执行 (`term_run_shell`)、全屏截屏与剪贴板读写（鉴权、审计日志与 Ctrl+Alt+Shift+K 急停仍保持生效）。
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
      <section className="neko-card space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <FolderOpen className="h-4 w-4" />
            </div>
            <div>
              <h2 className="m-0 text-[13.5px] font-bold">文件系统模块 (Filesystem)</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                严格限制在工作区根目录内，防路径穿越、符号链接逃逸与 ADS 注入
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
          <div className="ml-auto flex items-center gap-2 text-xs" style={{ color: 'var(--muted)' }}>
            <span>软删除至 .mcp_trash</span>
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
              <h2 className="m-0 text-[13.5px] font-bold">终端命令模块 (Terminal)</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                强制 shell=False 结构化白名单 + Windows Job Object 超时回收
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
                <div className="font-bold">高危指令拦截（含 Turbo 模式）</div>
                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                  默认拦截破坏性磁盘/根目录强删、引导/卷影/注册表凭据篡改、关机重启、防火墙/Defender 关闭、远程管道脚本、混淆载荷及 NekoPilot/核心进程强杀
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
                      onClick={() => {
                        const next = (draft.modules.terminal.custom_blocked_patterns ?? []).filter(
                          (_, i) => i !== idx,
                        )
                        setDraft({
                          ...draft,
                          modules: {
                            ...draft.modules,
                            terminal: {
                              ...draft.modules.terminal,
                              custom_blocked_patterns: next,
                            },
                          },
                        })
                      }}
                      className="opacity-70 hover:opacity-100"
                      title="移除规则"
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
              <h2 className="m-0 text-[13.5px] font-bold">桌面 GUI 操控模块 (Desktop GUI)</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                窗口级白名单截屏、UIA 控件树读取、相对坐标钳制与危险热键拦截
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
            <Search className="h-3.5 w-3.5" />
            {scanningWins ? '扫描中...' : '扫描当前窗口并加白'}
          </button>
          <div className="ml-auto flex flex-wrap items-center gap-4 text-xs" style={{ color: 'var(--muted)' }}>
            <div className="flex items-center gap-2" title="默认使用 Win32 窗口消息与 PrintWindow 后台操控，不抢焦点、不移动主机光标（少数直连输入的游戏可单次传 background=false 回退前台）">
              <span>默认后台静默操控（不占光标）</span>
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
            <div className="flex items-center gap-2" title="MCP 调用 GUI 操控电脑时，在屏幕正上方显示不抢焦点、鼠标可穿透的提醒条（截屏自动排除），几秒无操作后自动隐藏">
              <span>操控时屏幕上方提醒</span>
              <PillSwitch
                label="操控时屏幕上方提醒"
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
            <div className="flex items-center gap-2">
              <span>允许纯文本剪贴板</span>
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
              <h2 className="m-0 text-[13.5px] font-bold">系统与应用管理模块 (System)</h2>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                白名单别名启动应用、PID 归属追踪防误杀、脱敏系统遥测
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
            <div className="font-semibold">允许远程提权启动应用 (allow_elevated_launch)</div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              开启后允许 Agent 调用 sys_launch_app(..., elevate=true)：NekoPilot 处于管理员模式时静默无弹窗直开并追踪 PID，普通权限下回退为弹本机 UAC 框
            </div>
          </div>
          <PillSwitch
            label="允许远程提权启动应用"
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
            <div className="font-semibold">允许远程受控重启引擎 (allow_engine_restart)</div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              默认关闭；开启后允许 Agent 调用 sys_restart_engine 优雅重启 Python 引擎并由桌面端自动重新拉起（sys_close_app 始终禁止关闭 NekoPilot 自身进程树）
            </div>
          </div>
          <PillSwitch
            label="允许远程受控重启引擎"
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
                  title="仅允许此应用在 elevate=true 时提权启动，无需开启全局提权开关"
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

      {/* OAuth 2.1 & CORS Allowed Origins */}
      <section className="neko-card space-y-3">
        <h2 className="m-0 text-[13.5px] font-bold">OAuth 2.1 认证与 Web 端跨域来源白名单 (CORS + PNA)</h2>
        <div className="neko-subbox flex flex-wrap items-center justify-between gap-4 px-3.5 py-2.5 text-xs">
          <div className="flex items-center gap-2.5">
            <span className="font-semibold">启用 OAuth 2.1 (PKCE + 自动发现)</span>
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
          <div className="flex items-center gap-2.5">
            <span style={{ color: 'var(--muted)' }}>允许动态客户端注册 (RFC 7591)</span>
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
          <div className="flex items-center gap-2.5">
            <span className="font-semibold">新设备本地二次确认 (信任设备名单)</span>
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
            <span style={{ color: 'var(--muted)' }}>授权确认码自动刷新</span>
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
                  setDraft({
                    ...draft,
                    server: {
                      ...draft.server,
                      cors_allowed_origins: draft.server.cors_allowed_origins.filter(
                        (o) => o !== origin,
                      ),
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
                  <b>全桌面 GUI 操控</b>：可对任意可见窗口与全屏截图、发送键鼠输入及读写系统剪贴板。
                </li>
                <li>
                  <b>任意应用启停</b>：可按任意路径启动程序、查看完整进程命令行并结束其他用户进程。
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
    </div>
  )
}
