import { useEffect, useState } from 'react'
import {
  AlertCircle,
  CheckCircle2,
  Download,
  ExternalLink,
  EyeOff,
  GitBranch,
  Loader2,
  RefreshCw,
  RotateCw,
  ShieldCheck,
  Sparkles,
  XCircle,
} from 'lucide-react'
import type { UpdatePreferences, UpdateState } from '../types'
import { backend } from '../wailsBridge'
import type { ConfirmModalState } from './ConfirmModal'

interface Props {
  updateState: UpdateState | null
  onStateChange: (st: UpdateState) => void
  onNotify: (type: 'ok' | 'err', text: string) => void
  onRequestConfirm: (state: ConfirmModalState) => void
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let val = bytes
  let idx = 0
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx++
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`
}

function formatCheckTime(iso: string): string {
  if (!iso) return '尚未检查'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

function PillSwitch({
  checked,
  disabled,
  onChange,
  label,
}: {
  checked: boolean
  disabled?: boolean
  onChange: (next: boolean) => void
  label: string
}) {
  return (
    <button
      type="button"
      role="switch"
      disabled={disabled}
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className="neko-switch"
    >
      <span />
    </button>
  )
}

export default function AppUpdateCard({
  updateState,
  onStateChange,
  onNotify,
  onRequestConfirm,
}: Props) {
  const [prefs, setPrefs] = useState<UpdatePreferences>({
    auto_check_updates: true,
    auto_download_updates: false,
    include_prerelease: false,
    ignored_version: '',
  })
  const [savingPrefs, setSavingPrefs] = useState(false)
  const [checkingLocal, setCheckingLocal] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [showNotes, setShowNotes] = useState(false)

  useEffect(() => {
    if (!backend.isAvailable()) return
    backend
      .getUpdatePreferences()
      .then(setPrefs)
      .catch(() => {})
    if (!updateState) {
      backend
        .getUpdateState()
        .then(onStateChange)
        .catch(() => {})
    }
  }, [])

  const status = updateState?.status || 'idle'
  const isChecking = checkingLocal || status === 'checking'
  const isDownloading = status === 'downloading' || status === 'verifying' || status === 'building'
  const isApplying = installing || status === 'applying'
  const isBusy = isChecking || isDownloading || isApplying

  const updatePref = async (patch: Partial<UpdatePreferences>, successMsg?: string) => {
    const next: UpdatePreferences = { ...prefs, ...patch }
    setPrefs(next)
    if (!backend.isAvailable()) return
    setSavingPrefs(true)
    try {
      const saved = await backend.saveUpdatePreferences(next)
      setPrefs(saved)
      const refreshed = await backend.getUpdateState()
      onStateChange(refreshed)
      if (successMsg) onNotify('ok', successMsg)
    } catch (e) {
      onNotify('err', `保存更新偏好失败：${String(e)}`)
    } finally {
      setSavingPrefs(false)
    }
  }

  const handleCheck = async () => {
    if (!backend.isAvailable() || isBusy) return
    setCheckingLocal(true)
    try {
      const st = await backend.checkForUpdates(true)
      onStateChange(st)
      if (st.status === 'error') {
        onNotify('err', st.error || '检查更新失败')
      } else if (st.has_update) {
        onNotify('ok', `发现新版本 v${st.latest_version}`)
      } else {
        onNotify('ok', `当前 v${st.current_version} 已是最新版本`)
      }
    } catch (e) {
      onNotify('err', `检查更新失败：${String(e)}`)
    } finally {
      setCheckingLocal(false)
    }
  }

  const handleDownload = async () => {
    if (!backend.isAvailable() || isBusy) return
    try {
      const st = await backend.downloadUpdate()
      onStateChange(st)
      if (st.status === 'ready') {
        onNotify('ok', `v${st.latest_version} 更新已就绪，点击「立即安装并重启」即可完成升级`)
      } else if (st.status === 'error' && st.error) {
        onNotify('err', st.error)
      }
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const handleCancelDownload = async () => {
    if (!backend.isAvailable()) return
    try {
      const st = await backend.cancelUpdateDownload()
      onStateChange(st)
      onNotify('ok', '已取消更新下载')
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const handleInstall = () => {
    if (!updateState) return
    onRequestConfirm({
      title: `确认安装 v${updateState.latest_version} 并重启 NekoPilot？`,
      description:
        '安装程序会先安全停止本地 MCP 引擎与公网隧道，备份旧版 NekoPilot.exe 并替换更新文件（绝不触碰 config.yaml、.env、logs 与 .cache），随后自动重启新版。',
      detail: updateState.sha256_verified
        ? `目标版本：v${updateState.latest_version} · SHA256 完整性校验已通过${updateState.signature_verified ? ' · Ed25519 签名已验证' : ''}`
        : `目标版本：v${updateState.latest_version} · 更新模式：${updateState.install_mode}`,
      confirmLabel: '立即安装并重启',
      tone: 'warn',
      onConfirm: async () => {
        setInstalling(true)
        try {
          await backend.installUpdateAndRestart()
          onNotify('ok', '正在关闭旧版本并应用更新，稍后将自动重启...')
        } catch (e) {
          setInstalling(false)
          onNotify('err', `启动更新安装失败：${String(e)}`)
        }
      },
    })
  }

  const handleToggleIgnore = async () => {
    if (!updateState?.latest_version) return
    const nextIgnored = updateState.is_ignored ? '' : updateState.latest_version
    try {
      const st = await backend.ignoreUpdateVersion(nextIgnored)
      onStateChange(st)
      setPrefs((prev) => ({ ...prev, ignored_version: nextIgnored }))
      onNotify('ok', nextIgnored ? `已忽略版本 v${nextIgnored} 的更新提示` : '已恢复新版本更新提示')
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  const installModeLabel = (() => {
    switch (updateState?.install_mode) {
      case 'release_zip':
        return '官方 Release 压缩包（全量热替）'
      case 'release_exe':
        return '官方单文件可执行程序'
      case 'git_source':
        return `Git 源码同步构建 (${updateState.git_branch || 'main'})`
      case 'manual_page':
        return '前往 Release 页面手动下载'
      default:
        return ''
    }
  })()

  const badgeStyle = (() => {
    if (status === 'ready') {
      return {
        bg: 'var(--good-soft)',
        color: 'var(--good)',
        border: '1px solid rgba(14, 165, 122, 0.28)',
        text: `v${updateState?.latest_version} 已就绪待安装`,
      }
    }
    if (updateState?.has_update) {
      return {
        bg: 'var(--accent-soft)',
        color: 'var(--accent)',
        border: '1px solid var(--line-strong)',
        text: updateState.is_ignored
          ? `发现 v${updateState.latest_version}（已忽略）`
          : `发现新版本 v${updateState.latest_version}`,
      }
    }
    if (status === 'up_to_date') {
      return {
        bg: 'var(--good-soft)',
        color: 'var(--good)',
        border: '1px solid rgba(14, 165, 122, 0.25)',
        text: '已是最新版本',
      }
    }
    if (status === 'error') {
      return {
        bg: 'var(--bad-soft)',
        color: 'var(--bad)',
        border: '1px solid rgba(220, 53, 69, 0.28)',
        text: '检查异常',
      }
    }
    return {
      bg: 'var(--surface-soft)',
      color: 'var(--muted)',
      border: '1px solid var(--line)',
      text: isChecking ? '正在检查...' : '自动更新已就绪',
    }
  })()

  return (
    <section
      id="tour-settings-updates"
      className="neko-card relative overflow-hidden space-y-3 scroll-mt-3"
    >
      {isBusy && <div className="neko-loading-bar" />}

      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            <Download className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0 text-[13.5px] font-bold">软件更新与自动升级</h2>
              <span
                className="mono rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                style={{ background: 'var(--surface-soft)', color: 'var(--ink)', border: '1px solid var(--line)' }}
              >
                当前 v{updateState?.current_version || '0.9.6'}
              </span>
              <span
                className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                style={{
                  background: badgeStyle.bg,
                  color: badgeStyle.color,
                  border: badgeStyle.border,
                }}
              >
                <span className="h-1.5 w-1.5 rounded-full" style={{ background: badgeStyle.color }} />
                {badgeStyle.text}
              </span>
            </div>
            <div className="text-[11.5px] mt-0.5" style={{ color: 'var(--muted)' }}>
              从 GitHub Releases 自动检查新版本，支持 SHA256 校验与一键热替重启（全程保护 config.yaml 与 .env）
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {updateState?.release_url && (
            <button
              type="button"
              onClick={() => backend.openExternalURL(updateState.release_url)}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
              data-tooltip="在浏览器中打开 GitHub Releases 页面"
            >
              <ExternalLink className="h-3.5 w-3.5" /> 发布页
            </button>
          )}
          <button
            type="button"
            disabled={isBusy}
            onClick={handleCheck}
            className="neko-btn neko-btn-primary py-1.5 px-3 text-xs"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isChecking ? 'animate-spin' : ''}`} />
            {isChecking ? '检查中...' : '立即检查更新'}
          </button>
        </div>
      </div>

      {/* Preferences Grid */}
      <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
        <div className="neko-subbox flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
          <div className="min-w-0">
            <div className="font-semibold">启动与定时自动检查</div>
            <div className="text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--muted)' }}>
              启动后静默检查，并每 6 小时自动巡检一次
            </div>
          </div>
          <PillSwitch
            label="启动与定时自动检查"
            checked={prefs.auto_check_updates}
            disabled={savingPrefs}
            onChange={(checked) =>
              void updatePref(
                { auto_check_updates: checked, include_prerelease: false },
                checked ? '已开启自动检查更新' : '已关闭自动检查更新',
              )
            }
          />
        </div>

        <div className="neko-subbox flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
          <div className="min-w-0">
            <div className="font-semibold">后台自动静默下载</div>
            <div className="text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--muted)' }}>
              发现 Release 新版时自动下载校验，就绪后再提示重启
            </div>
          </div>
          <PillSwitch
            label="后台自动静默下载"
            checked={prefs.auto_download_updates}
            disabled={savingPrefs || !prefs.auto_check_updates}
            onChange={(checked) =>
              void updatePref(
                { auto_download_updates: checked, include_prerelease: false },
                checked ? '已开启后台静默下载更新包' : '已关闭后台静默下载',
              )
            }
          />
        </div>
      </div>

      {/* Active Update Banner / Progress / Error */}
      {updateState && (updateState.has_update || status === 'error' || isDownloading) && (
        <div
          className="rounded-xl p-3.5 text-xs space-y-2.5"
          style={{
            background:
              status === 'error'
                ? 'var(--bad-soft)'
                : status === 'ready'
                  ? 'var(--good-soft)'
                  : 'var(--surface-soft)',
            border:
              status === 'error'
                ? '1px solid rgba(220, 53, 69, 0.3)'
                : status === 'ready'
                  ? '1px solid rgba(14, 165, 122, 0.32)'
                  : '1px solid var(--line-strong)',
          }}
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 space-y-1">
              <div className="flex flex-wrap items-center gap-2 font-bold">
                {status === 'error' ? (
                  <AlertCircle className="h-4 w-4 shrink-0" style={{ color: 'var(--bad)' }} />
                ) : status === 'ready' ? (
                  <CheckCircle2 className="h-4 w-4 shrink-0" style={{ color: 'var(--good)' }} />
                ) : (
                  <Sparkles className="h-4 w-4 shrink-0" style={{ color: 'var(--accent)' }} />
                )}
                <span>
                  {status === 'error'
                    ? updateState.status_message || '更新检查失败'
                    : `${updateState.release_name || `v${updateState.latest_version}`}`}
                </span>
                {updateState.is_prerelease && (
                  <span
                    className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                    style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                  >
                    Pre-release
                  </span>
                )}
                {updateState.sha256_verified && (
                  <span
                    className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                    style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                  >
                    <ShieldCheck className="h-3 w-3" />{' '}
                    {updateState.signature_verified ? 'Ed25519 + SHA256 已验签' : 'SHA256 已校验'}
                  </span>
                )}
              </div>

              <div className="text-[11.5px] leading-relaxed" style={{ color: status === 'error' ? 'var(--bad)' : 'var(--muted)' }}>
                {status === 'error' ? updateState.error : updateState.status_message}
              </div>

              {updateState.has_update && installModeLabel && (
                <div className="flex flex-wrap items-center gap-2 text-[11px]" style={{ color: 'var(--muted)' }}>
                  <span className="inline-flex items-center gap-1">
                    {updateState.install_mode === 'git_source' && <GitBranch className="h-3 w-3" />}
                    升级方式：{installModeLabel}
                  </span>
                  {updateState.asset_name && (
                    <span className="mono">
                      · {updateState.asset_name}
                      {updateState.asset_size > 0 ? ` (${formatBytes(updateState.asset_size)})` : ''}
                    </span>
                  )}
                </div>
              )}

              {updateState.has_update && updateState.install_mode === 'git_source' && updateState.git_dirty && (
                <div className="text-[11px] font-semibold" style={{ color: 'var(--warn)' }}>
                  检测到本地 Git 工作区有未提交变更，自动源码拉取前请先提交或暂存本地修改。
                </div>
              )}
            </div>

            {/* Action Buttons */}
            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              {updateState.release_notes && (
                <button
                  type="button"
                  onClick={() => setShowNotes((v) => !v)}
                  className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                >
                  {showNotes ? '收起更新说明' : '查看更新说明'}
                </button>
              )}

              {isDownloading && (
                <button
                  type="button"
                  onClick={handleCancelDownload}
                  className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                  style={{ color: 'var(--bad)' }}
                >
                  <XCircle className="h-3.5 w-3.5" /> 取消
                </button>
              )}

              {updateState.has_update && !isDownloading && status !== 'ready' && status !== 'applying' && (
                <>
                  {updateState.install_mode === 'manual_page' ? (
                    <button
                      type="button"
                      onClick={() => backend.openExternalURL(updateState.release_url)}
                      className="neko-btn neko-btn-primary py-1.5 px-3 text-xs"
                    >
                      <ExternalLink className="h-3.5 w-3.5" /> 前往下载页面
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={handleDownload}
                      className="neko-btn neko-btn-primary py-1.5 px-3 text-xs"
                    >
                      <Download className="h-3.5 w-3.5" />
                      {updateState.install_mode === 'git_source' ? '拉取源码并构建' : '下载更新包'}
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={handleToggleIgnore}
                    className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                    style={{ color: 'var(--muted)' }}
                  >
                    <EyeOff className="h-3 w-3" /> {updateState.is_ignored ? '取消忽略' : '忽略此版本'}
                  </button>
                </>
              )}

              {status === 'ready' && (
                <button
                  type="button"
                  disabled={isApplying}
                  onClick={handleInstall}
                  className="neko-btn neko-btn-primary py-1.5 px-3.5 text-xs"
                >
                  {isApplying ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCw className="h-3.5 w-3.5" />}
                  {isApplying ? '正在安装重启...' : '立即安装并重启'}
                </button>
              )}
            </div>
          </div>

          {/* Download / Build Progress Bar */}
          {isDownloading && (
            <div className="space-y-1.5 pt-1">
              <div className="h-2 w-full overflow-hidden rounded-full" style={{ background: 'var(--surface-strong)' }}>
                <div
                  className="h-full rounded-full transition-all duration-200"
                  style={{
                    width: `${Math.max(4, Math.min(100, updateState.progress_pct || 0))}%`,
                    background: 'linear-gradient(90deg, var(--accent), var(--accent-2))',
                  }}
                />
              </div>
              <div className="mono flex items-center justify-between text-[10.5px]" style={{ color: 'var(--muted)' }}>
                <span>
                  {updateState.total_bytes > 0
                    ? `${formatBytes(updateState.downloaded_bytes)} / ${formatBytes(updateState.total_bytes)}`
                    : updateState.status_message}
                </span>
                <span>
                  {updateState.speed_bps > 0 ? `${formatBytes(updateState.speed_bps)}/s · ` : ''}
                  {Math.round(updateState.progress_pct || 0)}%
                </span>
              </div>
            </div>
          )}

          {/* Expandable Release Notes */}
          {showNotes && updateState.release_notes && (
            <pre
              className="mono m-0 max-h-48 overflow-y-auto whitespace-pre-wrap rounded-lg p-3 text-[11px] leading-relaxed select-text"
              style={{
                background: 'var(--surface-strong)',
                border: '1px solid var(--line)',
                color: 'var(--ink)',
              }}
            >
              {updateState.release_notes}
            </pre>
          )}
        </div>
      )}

      {/* Compact Status Footer */}
      <div
        className="flex flex-wrap items-center justify-between gap-2 pt-2 text-[11px]"
        style={{ borderTop: '1px dashed var(--line)', color: 'var(--muted)' }}
      >
        <span>
          上次检查：{formatCheckTime(updateState?.last_checked_at || '')}
          {updateState?.latest_version ? ` · 远端最新 v${updateState.latest_version}` : ''}
        </span>
        <span className="mono">
          {updateState?.repo_slug || 'ProjectNekoX/NekoPilot'}
          {updateState?.is_git_repo ? ` · Git (${updateState.git_branch || 'main'})` : ''}
        </span>
      </div>
    </section>
  )
}
