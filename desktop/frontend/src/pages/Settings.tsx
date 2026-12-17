import { useEffect, useState } from 'react'
import {
  FolderOpen,
  HardDrive,
  Loader2,
  Monitor,
  Moon,
  Power,
  RefreshCw,
  Save,
  Shield,
  ShieldCheck,
  Sun,
  Trash2,
} from 'lucide-react'
import type { CacheStats, DesktopSettings, ThemePalette, UpdateState } from '../types'
import { backend } from '../wailsBridge'
import ConfirmModal, { type ConfirmModalState } from '../components/ConfirmModal'
import VisionBridgeCard from '../components/VisionBridgeCard'
import GameAddonsCard from '../components/GameAddonsCard'
import AppUpdateCard from '../components/AppUpdateCard'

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

interface Props {
  theme: 'light' | 'dark'
  palette: ThemePalette
  updateState: UpdateState | null
  onUpdateStateChange: (st: UpdateState) => void
  onChangeTheme: (t: 'light' | 'dark') => void
  onChangePalette: (p: ThemePalette) => void
  onRefresh: () => void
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

export default function Settings({
  theme,
  palette,
  updateState,
  onUpdateStateChange,
  onChangeTheme,
  onChangePalette,
  onRefresh,
  onNotify,
}: Props) {
  const [settings, setSettings] = useState<DesktopSettings>({
    close_action: 'tray',
    start_minimized: false,
    auto_start: false,
    run_as_admin: false,
    is_admin: false,
    tray_ready: true,
    cache_dir: './.cache',
    config_path: './config.yaml',
  })
  const [saving, setSaving] = useState(false)
  const [relaunching, setRelaunching] = useState(false)
  const [cacheStats, setCacheStats] = useState<CacheStats | null>(null)
  const [cleaningScope, setCleaningScope] = useState<string>('')
  const [loadingCache, setLoadingCache] = useState(false)
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  const loadCacheStats = async (showAnim = false) => {
    if (!backend.isAvailable()) return
    const started = performance.now()
    if (showAnim) setLoadingCache(true)
    try {
      const stats = await backend.getCacheStats()
      setCacheStats(stats)
    } catch {
      // ignore
    } finally {
      if (showAnim) {
        const elapsed = performance.now() - started
        if (elapsed < 280) {
          await new Promise((r) => window.setTimeout(r, 280 - elapsed))
        }
        setLoadingCache(false)
      }
    }
  }

  useEffect(() => {
    if (!backend.isAvailable()) return
    backend
      .getDesktopSettings()
      .then(setSettings)
      .catch(() => {})
    void loadCacheStats(false)
  }, [])

  const handleClearCache = (scope: string, label: string) => {
    const cat = cacheStats?.categories.find((c) => c.key === scope)
    const detailText =
      scope === 'all' && cacheStats
        ? `共 ${cacheStats.total_files} 个文件 · ${formatBytes(cacheStats.total_bytes)}`
        : cat
          ? `${cat.label}：${cat.files} 个文件 · ${formatBytes(cat.bytes)}`
          : label
    setConfirmState({
      title: `确认清理${label}？`,
      description: '将删除对应目录下的临时文件、编译测试或渲染缓存（不影响 config.yaml、.env 与信任设备名单）。',
      detail: detailText,
      confirmLabel: '确认清理',
      tone: 'danger',
      onConfirm: async () => {
        setCleaningScope(scope)
        try {
          const res = await backend.clearCache(scope)
          setCacheStats(res.after)
          const skipHint =
            res.skipped_files > 0 ? `（跳过 ${res.skipped_files} 个运行中占用文件）` : ''
          if (res.removed_files === 0 && res.freed_bytes === 0) {
            onNotify('ok', `${label}无需清理${skipHint}`)
          } else {
            onNotify(
              'ok',
              `已清理 ${label}：释放 ${formatBytes(res.freed_bytes)}，删除 ${res.removed_files} 个文件${skipHint}`,
            )
          }
        } catch (e) {
          onNotify('err', String(e))
        } finally {
          setCleaningScope('')
        }
      },
    })
  }

  const executeConfirm = async () => {
    if (!confirmState) return
    setConfirmBusy(true)
    try {
      await confirmState.onConfirm()
      setConfirmState(null)
    } finally {
      setConfirmBusy(false)
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const updated = await backend.saveDesktopSettings(
        settings.close_action,
        settings.start_minimized,
        settings.auto_start,
        settings.run_as_admin,
      )
      setSettings(updated)
      onNotify(
        'ok',
        updated.auto_start && updated.run_as_admin
          ? '已保存，已配置管理员静默开机自启计划任务，后续启动将默认以管理员权限运行'
          : updated.run_as_admin
            ? '已保存，下次启动应用将默认以管理员权限运行'
            : '桌面与系统设置已保存并立即生效',
      )
      window.setTimeout(onRefresh, 600)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setSaving(false)
    }
  }

  const handleRelaunchAsAdmin = async () => {
    setRelaunching(true)
    try {
      await backend.relaunchAsAdmin()
      onNotify('ok', '正在以管理员身份重新启动 NekoPilot...')
    } catch (e) {
      onNotify('err', String(e))
      setRelaunching(false)
    }
  }

  return (
    <div className="space-y-4 pb-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">应用设置</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            管理开机自启、托盘行为、自动更新、视觉桥接模型 (Vision Bridge)、界面主题及统一根目录缓存
          </p>
        </div>
        <button disabled={saving} onClick={handleSave} className="neko-btn neko-btn-primary shrink-0">
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
          {saving ? '保存中...' : '保存设置'}
        </button>
      </div>

      {/* 1. Startup & Window Close Behavior */}
      <section id="tour-settings-startup" className="neko-card space-y-2.5 scroll-mt-3">
        <div className="flex items-center gap-2.5">
          <div
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            <Power className="h-4 w-4" />
          </div>
          <div>
            <h2 className="m-0 text-[13.5px] font-bold">启动与托盘窗口行为</h2>
            <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
              托盘状态：{settings.tray_ready ? '系统托盘已就绪（右键可急停/重启/退出）' : '初始化中...'}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
          <div className="neko-subbox flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
            <div className="min-w-0">
              <div className="font-semibold">Windows 开机自动启动</div>
              <div className="text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--muted)' }}>
                {settings.run_as_admin
                  ? '通过系统计划任务静默提权自启，免 UAC 弹窗'
                  : '登录 Windows 后自动拉起桌面端与 MCP 引擎'}
              </div>
            </div>
            <PillSwitch
              label="Windows 开机自动启动"
              checked={settings.auto_start}
              onChange={(checked) => setSettings({ ...settings, auto_start: checked })}
            />
          </div>

          <div className="neko-subbox flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
            <div className="min-w-0">
              <div className="font-semibold">开机启动时静默最小化到托盘</div>
              <div className="text-[11px] mt-0.5 leading-snug" style={{ color: 'var(--muted)' }}>
                开机自启时不弹出主窗口，直接在系统托盘后台常驻
              </div>
            </div>
            <PillSwitch
              label="开机启动时最小化到托盘"
              checked={settings.start_minimized}
              onChange={(checked) => setSettings({ ...settings, start_minimized: checked })}
            />
          </div>
        </div>

        <div className="neko-subbox flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold">默认以管理员权限运行（管理员模式）</span>
              <span
                className="rounded-full px-2 py-0.5 text-[10px] font-bold"
                style={{
                  background: settings.is_admin ? 'var(--good-soft)' : 'var(--surface-soft)',
                  color: settings.is_admin ? 'var(--good)' : 'var(--muted)',
                }}
              >
                {settings.is_admin ? '当前：管理员权限' : '当前：普通用户权限'}
              </span>
            </div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              开启后下次启动默认以管理员身份运行，可免弹窗启动需提权应用，并解除 UIPI 隔离操控高权限窗口
            </div>
          </div>
          <div className="flex items-center gap-2.5 shrink-0">
            {!settings.is_admin && (
              <button
                type="button"
                disabled={relaunching}
                onClick={handleRelaunchAsAdmin}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                style={{ color: 'var(--accent)' }}
                data-tooltip="立即触发一次 UAC，以管理员身份重启 NekoPilot"
              >
                {relaunching ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Shield className="h-3.5 w-3.5" />}
                {relaunching ? '重启中...' : '立即以管理员重启'}
              </button>
            )}
            {settings.is_admin && (
              <span
                className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-bold"
                style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
              >
                <ShieldCheck className="h-3.5 w-3.5" /> 已提权
              </span>
            )}
            <PillSwitch
              label="默认以管理员权限运行"
              checked={settings.run_as_admin}
              onChange={(checked) => setSettings({ ...settings, run_as_admin: checked })}
            />
          </div>
        </div>

        <div className="neko-subbox flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5 text-xs">
          <div>
            <div className="font-semibold">点击窗口关闭按钮 (×) 时的行为</div>
            <div className="text-[11px] mt-0.5" style={{ color: 'var(--muted)' }}>
              推荐选择「最小化到系统托盘」，保持本地 MCP 服务后台持续在线
            </div>
          </div>
          <div className="neko-modes">
            <button
              aria-pressed={settings.close_action === 'tray'}
              onClick={() => setSettings({ ...settings, close_action: 'tray' })}
            >
              最小化到托盘
            </button>
            <button
              aria-pressed={settings.close_action === 'exit'}
              onClick={() => setSettings({ ...settings, close_action: 'exit' })}
            >
              直接退出程序
            </button>
          </div>
        </div>
      </section>

      {/* 2. Vision Bridge Model Configuration */}
      <VisionBridgeCard onNotify={onNotify} onRequestConfirm={setConfirmState} />

      {/* 2.5 Optional Game Acceleration Add-ons (DXGI / OpenCV / ONNX Runtime) */}
      <GameAddonsCard onNotify={onNotify} />

      {/* 3. Appearance & Unified Root Cache */}
      <section className="neko-card space-y-2.5">
        <div className="flex items-center gap-2.5">
          <div
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent-2)' }}
          >
            <Monitor className="h-4 w-4" />
          </div>
          <div>
            <h2 className="m-0 text-[13.5px] font-bold">外观主题与本地存储</h2>
            <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
              所有 WebView2、Python 临时文件与构建缓存均统一收拢在项目根路径 .cache 下，不占用 C 盘
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 lg:grid-cols-12">
          <div className="neko-subbox flex flex-col justify-between gap-2 px-3.5 py-2.5 text-xs lg:col-span-6">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold">配色方案</span>
              <div className="neko-modes">
                <button
                  type="button"
                  aria-pressed={palette === 'sakura'}
                  onClick={() => onChangePalette('sakura')}
                >
                  <span
                    className="mr-1.5 inline-block h-2.5 w-2.5 rounded-full align-middle"
                    style={{ background: 'linear-gradient(135deg, #e2588d, #c084fc)' }}
                  />
                  樱花暮玫
                </button>
                <button
                  type="button"
                  aria-pressed={palette === 'azure'}
                  onClick={() => onChangePalette('azure')}
                >
                  <span
                    className="mr-1.5 inline-block h-2.5 w-2.5 rounded-full align-middle"
                    style={{ background: 'linear-gradient(135deg, #0d8de8, #16b8c4)' }}
                  />
                  海盐天青
                </button>
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold">明暗模式</span>
              <div className="neko-modes">
                <button type="button" aria-pressed={theme === 'light'} onClick={() => onChangeTheme('light')}>
                  <Sun className="mr-1 inline h-3 w-3" />{' '}
                  {palette === 'azure' ? '浅色海盐青' : '浅色樱花粉'}
                </button>
                <button type="button" aria-pressed={theme === 'dark'} onClick={() => onChangeTheme('dark')}>
                  <Moon className="mr-1 inline h-3 w-3" />{' '}
                  {palette === 'azure' ? '深色星海夜' : '深色暮玫夜'}
                </button>
              </div>
            </div>
          </div>

          <div className="neko-subbox flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 text-xs lg:col-span-6">
            <div className="min-w-0 flex-1">
              <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                统一缓存根目录 (WebView2 / Temp / PyCache)
              </div>
              <div className="mono truncate font-semibold mt-0.5 select-text" data-tooltip={settings.cache_dir}>
                {settings.cache_dir}
              </div>
            </div>
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                onClick={() => backend.openCacheFolder()}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
              >
                <FolderOpen className="h-3.5 w-3.5" /> 缓存目录
              </button>
              <button
                onClick={() => backend.openConfigFolder()}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
              >
                <FolderOpen className="h-3.5 w-3.5" /> 项目目录
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* 4. Cache Inspection & Cleanup */}
      <section id="tour-settings-cache" className="neko-card relative overflow-hidden space-y-3 scroll-mt-3">
        {(loadingCache || cleaningScope !== '') && <div className="neko-loading-bar" />}
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-8 w-8 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <HardDrive className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 className="m-0 text-[13.5px] font-bold">缓存占用与清理</h2>
                <span
                  className="mono rounded-full px-2 py-0.5 text-[11px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  {cacheStats ? formatBytes(cacheStats.total_bytes) : '统计中...'}
                </span>
                {cacheStats && (
                  <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                    共 {cacheStats.total_files} 个文件
                  </span>
                )}
              </div>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                安全清理临时文件、Python 字节码、构建测试缓存与 WebView2 渲染缓存（不影响 config.yaml 与信任设备名单）
              </div>
            </div>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <button
              onClick={() => void loadCacheStats(true)}
              disabled={cleaningScope !== '' || loadingCache}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingCache ? 'animate-spin' : ''}`} />{' '}
              {loadingCache ? '统计中...' : '刷新统计'}
            </button>
            <button
              onClick={() => handleClearCache('all', '全部缓存')}
              disabled={cleaningScope !== ''}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
              style={{ color: 'var(--bad)' }}
            >
              {cleaningScope === 'all' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
              {cleaningScope === 'all' ? '清理中...' : '一键清理全部缓存'}
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
          {(cacheStats?.categories ?? []).map((cat) => (
            <div
              key={cat.key}
              className="neko-subbox flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs"
            >
              <div className="min-w-0 space-y-0.5">
                <div className="flex items-center gap-2">
                  <span className="font-bold">{cat.label}</span>
                  <span
                    className="mono rounded-md px-1.5 py-0.5 text-[10.5px] font-bold"
                    style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                  >
                    {formatBytes(cat.bytes)}
                  </span>
                </div>
                <div className="truncate text-[11px]" style={{ color: 'var(--muted)' }}>
                  {cat.files} 个文件 · {cat.note}
                </div>
              </div>
              <button
                disabled={cleaningScope !== '' || cat.files === 0}
                onClick={() => handleClearCache(cat.key, cat.label)}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px] shrink-0"
                style={{ color: cat.files > 0 ? 'var(--bad)' : 'var(--muted)' }}
              >
                {cleaningScope === cat.key ? <Loader2 className="h-3 w-3 animate-spin" /> : <Trash2 className="h-3 w-3" />}
                {cleaningScope === cat.key ? '清理中...' : '清理'}
              </button>
            </div>
          ))}
        </div>
      </section>

      {/* 5. Software Updates & Auto-Upgrade */}
      <AppUpdateCard
        updateState={updateState}
        onStateChange={onUpdateStateChange}
        onNotify={onNotify}
        onRequestConfirm={setConfirmState}
      />

      <ConfirmModal
        state={confirmState}
        busy={confirmBusy}
        onCancel={() => setConfirmState(null)}
        onConfirm={executeConfirm}
      />
    </div>
  )
}
