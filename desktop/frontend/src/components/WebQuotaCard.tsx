import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Gauge,
  Globe,
  KeyRound,
  Loader2,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import type {
  ProviderQuota,
  QuotaSnapshot,
  QuotaWindow,
  WebQuotaCredentialsUpdate,
  WebQuotaCredentialStatus,
} from '../types'
import { backend } from '../wailsBridge'
import ConfirmModal, { type ConfirmModalState } from './ConfirmModal'

interface Props {
  onNotify: (type: 'ok' | 'err', text: string) => void
}

const MODE_STORAGE_KEY = 'nekopilot_quota_display_mode'
const COUNT_STORAGE_KEY = 'nekopilot_quota_visible_count'
const HEIGHT_STORAGE_KEY = 'nekopilot_quota_card_height'
const LAST_GOOD_STORAGE_KEY = 'nekopilot_quota_last_good_v1'
const DEFAULT_CARD_HEIGHT = 194

let cachedQuotaSnapshot: QuotaSnapshot | null = null

function readSavedLastGood(): Record<string, ProviderQuota> {
  try {
    const raw = window.localStorage.getItem(LAST_GOOD_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed === 'object') {
      return parsed as Record<string, ProviderQuota>
    }
  } catch {
    // ignore
  }
  return {}
}

function saveLastGoodMap(map: Record<string, ProviderQuota>) {
  try {
    window.localStorage.setItem(LAST_GOOD_STORAGE_KEY, JSON.stringify(map))
  } catch {
    // ignore
  }
}

function clearSavedLastGoodProvider(provider: string) {
  const map = readSavedLastGood()
  if (provider in map) {
    delete map[provider]
    saveLastGoodMap(map)
  }
}

function hasUsableQuotaData(p: ProviderQuota | undefined): boolean {
  if (!p) return false
  if (p.windows && p.windows.some((w) => w && w.available)) return true
  return Boolean((p.five_hour && p.five_hour.available) || (p.weekly && p.weekly.available))
}

function mergeWithLocalFallback(snap: QuotaSnapshot): QuotaSnapshot {
  const saved = readSavedLastGood()
  let dirty = false
  const mergedProviders = (snap.providers ?? []).map((p) => {
    if (p.status === 'ok') {
      saved[p.provider] = p
      dirty = true
      return p
    }
    if (p.status === 'unconfigured') {
      if (p.provider in saved) {
        delete saved[p.provider]
        dirty = true
      }
      return p
    }
    if (p.status === 'stale') {
      if (hasUsableQuotaData(p)) {
        saved[p.provider] = { ...p, status: 'ok', error: '' }
        dirty = true
      }
      return p
    }
    if (p.status === 'error') {
      const prev = saved[p.provider]
      if (hasUsableQuotaData(prev)) {
        return {
          ...prev,
          status: 'stale' as const,
          error: p.error,
          hint: p.hint,
          manual_set: p.manual_set,
          auto_detected: p.auto_detected,
          source_label: p.source_label || prev.source_label,
        }
      }
    }
    return p
  })
  if (dirty) {
    saveLastGoodMap(saved)
  }
  return {
    ...snap,
    providers: mergedProviders,
  }
}

function formatSnapshotTime(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate()
  if (sameDay) {
    return d.toLocaleTimeString('zh-CN', {
      hour12: false,
      hour: '2-digit',
      minute: '2-digit',
    })
  }
  return d.toLocaleString('zh-CN', {
    hour12: false,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function summarizeQuotaError(raw: string): string {
  const s = (raw || '').trim()
  if (!s) return '额度拉取失败'
  const low = s.toLowerCase()
  if (low.includes('/sorry/index') || low.includes('stopped after 10 redirects')) {
    return '触发 Google 风控验证（/sorry），已暂停重试并保留上次快照'
  }
  if (s.length > 92) {
    return `${s.slice(0, 90)}…`
  }
  return s
}

function readSavedVisibleCount(): number {
  try {
    const n = Number(window.localStorage.getItem(COUNT_STORAGE_KEY))
    if (Number.isFinite(n) && n >= 1 && n <= 3) return Math.round(n)
  } catch {
    // ignore
  }
  return 2
}

function saveVisibleCount(count: number) {
  try {
    window.localStorage.setItem(COUNT_STORAGE_KEY, String(Math.max(1, Math.min(3, count))))
  } catch {
    // ignore
  }
}

function readSavedCardHeight(): number {
  try {
    const n = Number(window.localStorage.getItem(HEIGHT_STORAGE_KEY))
    if (Number.isFinite(n) && n >= 160 && n <= 320) return Math.round(n)
  } catch {
    // ignore
  }
  return DEFAULT_CARD_HEIGHT
}

function saveCardHeight(height: number) {
  try {
    const clamped = Math.round(Math.max(160, Math.min(320, height)))
    window.localStorage.setItem(HEIGHT_STORAGE_KEY, String(clamped))
  } catch {
    // ignore
  }
}

function formatCountdown(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '即将重置'
  const totalMin = Math.ceil(sec / 60)
  const days = Math.floor(totalMin / (60 * 24))
  const hours = Math.floor((totalMin % (60 * 24)) / 60)
  const mins = totalMin % 60
  if (days > 0) {
    return hours > 0 ? `${days}天 ${hours}小时后重置` : `${days}天后重置`
  }
  if (hours > 0) {
    return mins > 0 ? `${hours}h ${mins}m 后重置` : `${hours}h 后重置`
  }
  return `${Math.max(1, mins)}m 后重置`
}

function formatLocalResetTime(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('zh-CN', {
    hour12: false,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function formatSyncTime(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleTimeString('zh-CN', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function computeLiveResetSec(win: QuotaWindow, nowMs: number): number {
  if (win.resets_at) {
    const target = Date.parse(win.resets_at)
    if (!Number.isNaN(target)) {
      return Math.max(0, Math.ceil((target - nowMs) / 1000))
    }
  }
  return Math.max(0, win.reset_in_sec || 0)
}

function barColor(usedPct: number): string {
  if (usedPct >= 90) return 'var(--bad)'
  if (usedPct >= 65) return 'var(--warn)'
  return 'linear-gradient(90deg, var(--accent), var(--accent-2))'
}

function textTone(usedPct: number): string {
  if (usedPct >= 90) return 'var(--bad)'
  if (usedPct >= 65) return 'var(--warn)'
  return 'var(--accent)'
}

function statusBadge(status: ProviderQuota['status']): { label: string; bg: string; color: string } {
  switch (status) {
    case 'ok':
      return { label: '在线同步', bg: 'var(--good-soft)', color: 'var(--good)' }
    case 'stale':
      return { label: '缓存快照', bg: 'var(--warn-soft)', color: 'var(--warn)' }
    case 'error':
      return { label: '获取失败', bg: 'var(--bad-soft)', color: 'var(--bad)' }
    default:
      return { label: '未配置', bg: 'var(--surface-soft)', color: 'var(--muted)' }
  }
}

export default function WebQuotaCard({ onNotify }: Props) {
  const [snapshot, setSnapshot] = useState<QuotaSnapshot | null>(() => cachedQuotaSnapshot)
  const [loading, setLoading] = useState(false)
  const [manualRefreshing, setManualRefreshing] = useState(false)
  const [skeletonCount, setSkeletonCount] = useState<number>(readSavedVisibleCount)
  const [cardHeight, setCardHeight] = useState<number>(readSavedCardHeight)
  const gridRef = useRef<HTMLDivElement | null>(null)
  const [showRemaining, setShowRemaining] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(MODE_STORAGE_KEY) === 'remaining'
    } catch {
      return false
    }
  })
  const [nowMs, setNowMs] = useState(() => Date.now())

  // Credentials modal state
  const [configOpen, setConfigOpen] = useState(false)
  const [credStatus, setCredStatus] = useState<WebQuotaCredentialStatus | null>(null)
  const [claudeKeyInput, setClaudeKeyInput] = useState('')
  const [claudeOrgInput, setClaudeOrgInput] = useState('')
  const [chatgptTokenInput, setChatgptTokenInput] = useState('')
  const [chatgptAccInput, setChatgptAccInput] = useState('')
  const [geminiCookieInput, setGeminiCookieInput] = useState('')
  const [savingCreds, setSavingCreds] = useState(false)
  const [browserAuthProvider, setBrowserAuthProvider] = useState<string>('')

  // Two-step confirmation for clearing credentials
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  const fetchQuota = async (force = false, silent = true) => {
    if (!backend.isAvailable()) return
    const startedAt = performance.now()
    setLoading(true)
    if (force) setManualRefreshing(true)
    try {
      const rawSnap = await backend.getWebQuota(force)
      if (force) {
        const elapsed = performance.now() - startedAt
        if (elapsed < 320) {
          await new Promise((r) => window.setTimeout(r, 320 - elapsed))
        }
      }
      const snap = mergeWithLocalFallback(rawSnap)
      cachedQuotaSnapshot = snap
      setSnapshot(snap)
      const count = (snap.providers ?? []).filter((p) => p.status !== 'unconfigured').length
      if (count > 0) {
        setSkeletonCount(count)
        saveVisibleCount(count)
      }
      if (!silent) {
        onNotify('ok', '已刷新网页端额度')
      }
    } catch (e) {
      if (!silent) {
        onNotify('err', `刷新额度失败: ${String(e)}`)
      }
    } finally {
      setLoading(false)
      setManualRefreshing(false)
    }
  }

  const openConfigModal = async () => {
    setConfigOpen(true)
    setClaudeKeyInput('')
    setChatgptTokenInput('')
    setGeminiCookieInput('')
    if (!backend.isAvailable()) return
    try {
      const st = await backend.getWebQuotaCredentialStatus()
      setCredStatus(st)
      setClaudeOrgInput(st.claude_org_id || '')
      setChatgptAccInput(st.chatgpt_account_id || '')
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  useEffect(() => {
    fetchQuota(false, true)
    const poll = window.setInterval(() => {
      fetchQuota(false, true)
    }, 30_000)
    return () => window.clearInterval(poll)
  }, [])

  useEffect(() => {
    const tick = window.setInterval(() => setNowMs(Date.now()), 15_000)
    return () => window.clearInterval(tick)
  }, [])

  useEffect(() => {
    if (!configOpen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !savingCreds && !confirmState) {
        setConfigOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [configOpen, savingCreds, confirmState])

  const toggleDisplayMode = () => {
    setShowRemaining((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(MODE_STORAGE_KEY, next ? 'remaining' : 'used')
      } catch {
        // ignore
      }
      return next
    })
  }

  const handleSaveCredentials = async () => {
    if (!backend.isAvailable()) return
    setSavingCreds(true)
    try {
      const upd: WebQuotaCredentialsUpdate = {}
      if (claudeKeyInput.trim() !== '') upd.claude_session_key = claudeKeyInput.trim()
      if (claudeOrgInput.trim() !== (credStatus?.claude_org_id || '')) {
        upd.claude_org_id = claudeOrgInput.trim()
      }
      if (chatgptTokenInput.trim() !== '') upd.chatgpt_token = chatgptTokenInput.trim()
      if (chatgptAccInput.trim() !== (credStatus?.chatgpt_account_id || '')) {
        upd.chatgpt_account_id = chatgptAccInput.trim()
      }
      if (geminiCookieInput.trim() !== '') upd.gemini_cookie = geminiCookieInput.trim()

      const nextStatus = await backend.saveWebQuotaCredentials(upd)
      setCredStatus(nextStatus)
      setClaudeKeyInput('')
      setChatgptTokenInput('')
      setGeminiCookieInput('')
      onNotify('ok', '凭据已安全保存至本地 .env，正在刷新额度')
      setConfigOpen(false)
      await fetchQuota(true, true)
    } catch (e) {
      onNotify('err', `保存凭据失败: ${String(e)}`)
    } finally {
      setSavingCreds(false)
    }
  }

  const requestClearProvider = (provider: 'claude' | 'chatgpt' | 'gemini', label: string) => {
    setConfirmState({
      title: `清除 ${label} 手动凭据？`,
      description: `确认后将从本地 .env 中移除已保存的 ${label} 网页凭据。如果本机存在对应 CLI 登录态，仍会继续自动探测。`,
      confirmLabel: '确认清除',
      tone: 'danger',
      onConfirm: async () => {
        const nextStatus = await backend.clearWebQuotaCredentials(provider)
        clearSavedLastGoodProvider(provider)
        setCredStatus(nextStatus)
        if (provider === 'claude') {
          setClaudeKeyInput('')
          setClaudeOrgInput('')
        } else if (provider === 'chatgpt') {
          setChatgptTokenInput('')
          setChatgptAccInput('')
        } else {
          setGeminiCookieInput('')
        }
        onNotify('ok', `已清除 ${label} 的本地手动凭据`)
        await fetchQuota(true, true)
      },
    })
  }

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

  const handleStartBrowserAuth = async (provider: string, label: string) => {
    if (!backend.isAvailable() || browserAuthProvider) return
    setBrowserAuthProvider(provider)
    const tip =
      provider === 'chatgpt'
        ? `已在默认浏览器打开 ${label} 会话页，按 Ctrl+A → Ctrl+C 复制内容即可自动保存`
        : `已在默认浏览器打开 ${label}，在 F12 复制请求头 Cookie 或 Copy as cURL 即可自动保存`
    onNotify('ok', tip)
    try {
      const res = await backend.startWebQuotaBrowserAuth(provider)
      if (res?.credential_status) {
        setCredStatus(res.credential_status)
        setClaudeOrgInput(res.credential_status.claude_org_id || '')
        setChatgptAccInput(res.credential_status.chatgpt_account_id || '')
      }
      onNotify('ok', res?.message || `已自动捕获 ${label} 网页凭据，正在刷新额度`)
      await fetchQuota(true, true)
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setBrowserAuthProvider('')
    }
  }

  const handleCancelBrowserAuth = async () => {
    if (!backend.isAvailable()) return
    try {
      await backend.cancelWebQuotaBrowserAuth()
    } catch {
      // ignore
    }
  }

  const renderWindow = (win: QuotaWindow | undefined, fallbackLabel: string, isStale = false) => {
    if (!win || !win.available) {
      return (
        <div className="space-y-1">
          <div className="flex items-center justify-between text-[11px]">
            <span style={{ color: 'var(--muted)' }}>{fallbackLabel}</span>
            <span className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
              暂无数据
            </span>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full" style={{ background: 'var(--line)' }} />
        </div>
      )
    }

    const used = Math.max(0, Math.min(100, win.used_percent))
    const remaining = Math.max(0, Math.round((100 - used) * 10) / 10)
    const displayVal = showRemaining ? remaining : used
    const barWidth = displayVal <= 0 ? 0 : Math.min(100, Math.max(3, displayVal))
    const liveSec = computeLiveResetSec(win, nowMs)
    const exactReset = formatLocalResetTime(win.resets_at)
    const countdownLabel =
      isStale && liveSec <= 0 ? '原定重置时间已过（待恢复同步）' : formatCountdown(liveSec)

    return (
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-2 text-[11px]">
          <span className="font-semibold" style={{ color: 'var(--ink)' }}>
            {win.label || fallbackLabel}
          </span>
          <span className="mono font-extrabold" style={{ color: textTone(used) }}>
            {showRemaining ? `剩余 ${displayVal}%` : `已用 ${displayVal}%`}
          </span>
        </div>
        <div
          className="h-1.5 w-full overflow-hidden rounded-full"
          style={{ background: 'var(--line)' }}
        >
          <div
            className="h-full rounded-full transition-all duration-500"
            style={{
              width: `${barWidth}%`,
              background: barColor(used),
              opacity: isStale ? 0.78 : 1,
            }}
          />
        </div>
        {(win.resets_at || liveSec > 0) && (
          <div
            className="flex items-center justify-between gap-1 text-[10.5px]"
            style={{ color: 'var(--muted)' }}
          >
            <span className="inline-flex items-center gap-1">
              <Clock className="h-2.5 w-2.5 shrink-0" />
              {countdownLabel}
            </span>
            {exactReset && <span className="mono">{exactReset}</span>}
          </div>
        )}
      </div>
    )
  }

  const visibleProviders: ProviderQuota[] = (snapshot?.providers ?? []).filter(
    (p) => p.status !== 'unconfigured',
  )

  useLayoutEffect(() => {
    if (snapshot === null || visibleProviders.length === 0) return
    const el = gridRef.current
    if (!el) return
    const measure = () => {
      const firstCard = el.firstElementChild as HTMLElement | null
      if (!firstCard) return
      const h = Math.round(firstCard.getBoundingClientRect().height)
      if (h >= 160 && h <= 320) {
        saveCardHeight(h)
        setCardHeight((prev) => (Math.abs(prev - h) > 1 ? h : prev))
      }
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [snapshot, visibleProviders.length])

  const effectiveColsCount = snapshot === null ? skeletonCount : visibleProviders.length
  const gridColsClass =
    effectiveColsCount <= 1
      ? 'grid-cols-1'
      : effectiveColsCount === 2
        ? 'grid-cols-1 md:grid-cols-2'
        : 'grid-cols-1 lg:grid-cols-3'

  const activeBadgeText =
    visibleProviders.length > 0
      ? visibleProviders.map((p) => p.name.split(' ')[0]).join(' · ')
      : 'Claude · ChatGPT · Gemini'

  const browserAuthGuideText =
    browserAuthProvider === 'chatgpt'
      ? '已在默认浏览器打开 ChatGPT 会话页：按 Ctrl+A → Ctrl+C 复制全部内容，捕获后将自动切回应用并刷新额度...'
      : browserAuthProvider === 'claude'
        ? '已在默认浏览器打开 Claude：F12 复制请求头 Cookie、sessionKey 或 Copy as cURL，捕获后将自动切回应用并刷新额度...'
        : '已在默认浏览器打开 Gemini：F12 → Network 复制任意请求的 Cookie 或 Copy as cURL，捕获后将自动切回应用并刷新额度...'

  return (
    <>
      <div id="tour-web-quota" className="neko-card relative overflow-hidden space-y-3">
        {loading && <div className="neko-loading-bar" />}
        <div className="flex min-h-[28px] flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Gauge className="h-4 w-4 shrink-0" style={{ color: 'var(--accent)' }} />
            <h2 className="m-0 text-[13.5px] font-bold whitespace-nowrap">
              网页端额度监控
            </h2>
            <span
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold whitespace-nowrap"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              {activeBadgeText}
            </span>
            {snapshot?.fetched_at && (
              <span className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
                更新于 {formatSyncTime(snapshot.fetched_at)}
                {snapshot.cached ? ' (缓存)' : ''}
              </span>
            )}
            {loading && snapshot !== null && (
              <span
                className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                style={{
                  background: 'var(--accent-soft)',
                  color: 'var(--accent)',
                  border: '1px solid var(--line-strong)',
                }}
              >
                <Loader2 className="h-2.5 w-2.5 animate-spin" />
                正在同步...
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {(snapshot === null || visibleProviders.length > 0) && (
              <button
                type="button"
                disabled={snapshot === null}
                onClick={toggleDisplayMode}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                data-tooltip="切换显示已用百分比或剩余百分比"
              >
                {showRemaining ? '视图：剩余 %' : '视图：已用 %'}
              </button>
            )}
            <button
              type="button"
              onClick={openConfigModal}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
            >
              <SlidersHorizontal className="h-3 w-3" /> 配置凭据
            </button>
            <button
              type="button"
              disabled={loading}
              onClick={() => fetchQuota(true, false)}
              className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
              style={loading ? { color: 'var(--accent)', borderColor: 'var(--line-strong)' } : undefined}
            >
              <RefreshCw className={`h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
              {loading ? '同步中...' : '刷新额度'}
            </button>
          </div>
        </div>

        {browserAuthProvider && (
          <div
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs"
            style={{
              background: 'var(--accent-soft)',
              color: 'var(--accent)',
              border: '1px solid rgba(244, 114, 182, 0.35)',
            }}
          >
            <span className="inline-flex items-center gap-2 font-semibold">
              <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
              {browserAuthGuideText}
            </span>
            <button
              type="button"
              onClick={handleCancelBrowserAuth}
              className="neko-btn neko-btn-soft py-0.5 px-2.5 text-[11px]"
            >
              取消监听
            </button>
          </div>
        )}

        <div className="relative">
          {snapshot === null ? (
            <div className={`grid gap-2.5 ${gridColsClass}`} aria-busy="true">
              {Array.from({ length: skeletonCount }).map((_, idx) => (
                <div
                  key={idx}
                  className="neko-subbox flex flex-col justify-between gap-2.5 p-3"
                  style={{ minHeight: `${cardHeight}px` }}
                >
                  <div className="space-y-2.5">
                    <div className="flex h-5 items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <div className="neko-skeleton-line w-24" style={{ height: '14px' }} />
                        <div className="neko-skeleton-line w-10 rounded-md" style={{ height: '16px' }} />
                      </div>
                      <div className="neko-skeleton-line w-14 rounded-full" style={{ height: '18px' }} />
                    </div>
                    <div className="space-y-2.5">
                      <div className="space-y-1">
                        <div className="flex h-4 items-center justify-between">
                          <div className="neko-skeleton-line w-16" style={{ height: '11px' }} />
                          <div className="neko-skeleton-line w-12" style={{ height: '11px' }} />
                        </div>
                        <div className="neko-skeleton-line w-full rounded-full" style={{ height: '6px' }} />
                        <div className="flex h-4 items-center justify-between">
                          <div className="neko-skeleton-line w-20" style={{ height: '10px' }} />
                          <div className="neko-skeleton-line w-16" style={{ height: '10px' }} />
                        </div>
                      </div>
                      <div className="space-y-1">
                        <div className="flex h-4 items-center justify-between">
                          <div className="neko-skeleton-line w-20" style={{ height: '11px' }} />
                          <div className="neko-skeleton-line w-12" style={{ height: '11px' }} />
                        </div>
                        <div className="neko-skeleton-line w-full rounded-full" style={{ height: '6px' }} />
                        <div className="flex h-4 items-center justify-between">
                          <div className="neko-skeleton-line w-24" style={{ height: '10px' }} />
                          <div className="neko-skeleton-line w-16" style={{ height: '10px' }} />
                        </div>
                      </div>
                    </div>
                  </div>
                  <div
                    className="flex items-center justify-between gap-2 pt-2"
                    style={{ borderTop: '1px solid var(--line)' }}
                  >
                    <div className="neko-skeleton-line w-28" style={{ height: '11px' }} />
                    <div className="neko-skeleton-line w-14" style={{ height: '11px' }} />
                  </div>
                </div>
              ))}
            </div>
          ) : visibleProviders.length === 0 ? (
            <div
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl px-3 py-2.5 text-xs"
              style={{
                background: 'var(--surface-soft)',
                color: 'var(--muted)',
                border: '1px dashed var(--line)',
              }}
            >
              <span>暂未配置任何平台额度（未配置的平台默认隐藏），点击右上角「配置凭据」即可接入 Claude / ChatGPT / Gemini。</span>
            </div>
          ) : (
            <div ref={gridRef} className={`grid gap-2.5 ${gridColsClass}`}>
              {visibleProviders.map((p) => {
                const st = statusBadge(p.status)
                return (
                  <div
                    key={p.provider}
                    className="neko-subbox flex flex-col justify-between gap-2.5 p-3"
                    style={{ minHeight: `${cardHeight}px` }}
                  >
                    <div className="space-y-2.5">
                      {/* Provider header */}
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <Sparkles className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                          <span className="truncate text-[12.5px] font-extrabold">{p.name}</span>
                          {p.plan && (
                            <span
                              className="shrink-0 rounded-md px-1.5 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                            >
                              {p.plan}
                            </span>
                          )}
                        </div>
                        <span
                          className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: st.bg, color: st.color }}
                          data-tooltip={
                            p.status === 'stale' && p.updated_at
                              ? `上次成功同步：${formatSnapshotTime(p.updated_at)}（当前展示缓存快照）`
                              : undefined
                          }
                        >
                          {p.status === 'stale' && p.updated_at
                            ? `缓存快照 · ${formatSnapshotTime(p.updated_at)}`
                            : st.label}
                        </span>
                      </div>

                      {/* Windows or Error panel */}
                      {p.status === 'ok' || p.status === 'stale' ? (
                        <div className="space-y-2.5">
                          {(() => {
                            const activeWindows =
                              p.windows && p.windows.length > 0
                                ? p.windows.filter((w) => w && w.available)
                                : [p.five_hour, p.weekly].filter((w): w is QuotaWindow =>
                                    Boolean(w && w.available),
                                  )
                            if (activeWindows.length === 0) {
                              return (
                                <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                                  当前账号未返回可用额度窗口
                                </div>
                              )
                            }
                            return activeWindows.map((win, idx) => (
                              <div key={`${win.label || 'win'}_${idx}`}>
                                {renderWindow(win, `额度窗口 ${idx + 1}`, p.status === 'stale')}
                              </div>
                            ))
                          })()}
                          {p.scope_label && (
                            <div
                              className="rounded-lg px-2 py-1 text-[10.5px] leading-snug"
                              style={{
                                background: 'var(--surface-soft)',
                                color: 'var(--muted)',
                              }}
                            >
                              {p.scope_label}
                            </div>
                          )}
                          {p.extra_label && (
                            <div className="text-[10.5px] font-medium" style={{ color: 'var(--muted)' }}>
                              {p.extra_label}
                            </div>
                          )}
                        </div>
                      ) : (
                        <div
                          className="rounded-lg px-2.5 py-2 text-[11px] leading-relaxed"
                          style={{
                            background: 'var(--bad-soft)',
                            color: 'var(--bad)',
                            border: '1px solid rgba(220, 53, 69, 0.24)',
                          }}
                          data-tooltip={p.error && p.error.length > 92 ? p.error : undefined}
                        >
                          <div className="flex items-start gap-1.5">
                            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                            <span className="break-words">{summarizeQuotaError(p.error || '')}</span>
                          </div>
                        </div>
                      )}

                      {p.status === 'stale' && p.error && (
                        <div
                          className="flex items-start gap-1.5 rounded-lg px-2 py-1.5 text-[10.5px] leading-snug"
                          style={{
                            background: 'var(--warn-soft)',
                            color: 'var(--warn)',
                            border: '1px solid rgba(217, 119, 6, 0.25)',
                          }}
                          data-tooltip={p.error}
                        >
                          <AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />
                          <span className="break-words">
                            刷新失败（已保留上次快照）：{summarizeQuotaError(p.error)}
                          </span>
                        </div>
                      )}
                      {p.status === 'ok' && p.hint && (
                        <div className="text-[10.5px] leading-snug" style={{ color: 'var(--muted)' }}>
                          {p.hint}
                        </div>
                      )}
                    </div>

                    {/* Footer meta */}
                    <div
                      className="flex items-center justify-between gap-2 pt-2 text-[10.5px]"
                      style={{ borderTop: '1px solid var(--line)', color: 'var(--muted)' }}
                    >
                      <span className="truncate">{p.source_label || '已配置'}</span>
                      <button
                        type="button"
                        disabled={Boolean(browserAuthProvider)}
                        onClick={() => handleStartBrowserAuth(p.provider, p.name)}
                        className="inline-flex shrink-0 items-center gap-1 font-semibold hover:underline disabled:opacity-50"
                        style={{
                          color: 'var(--accent)',
                          background: 'transparent',
                          border: 0,
                          cursor: browserAuthProvider ? 'not-allowed' : 'pointer',
                          padding: 0,
                        }}
                        data-tooltip-title="默认浏览器网页获取"
                        data-tooltip="在默认浏览器打开页面并监听剪贴板，复制凭据后自动保存、切回应用并刷新额度。"
                      >
                        {browserAuthProvider === p.provider ? (
                          <Loader2 className="h-2.5 w-2.5 animate-spin" />
                        ) : (
                          <Globe className="h-2.5 w-2.5" />
                        )}
                        {browserAuthProvider === p.provider ? '监听复制中' : '网页获取'}
                      </button>
                    </div>
                  </div>
                )
              })}
            </div>
          )}

          {loading && snapshot !== null && (
            <div className="neko-loading-overlay">
              <div
                className="inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-xs font-bold shadow-sm"
                style={{
                  background: 'var(--surface-strong)',
                  color: 'var(--accent)',
                  border: '1px solid var(--line-strong)',
                }}
              >
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {manualRefreshing ? '正在强制同步最新网页端额度...' : '正在后台同步网页端额度...'}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Credentials Configuration Modal */}
      {configOpen &&
        createPortal(
          <div
            className="fixed z-[110] flex items-center justify-center p-4"
            role="dialog"
            aria-modal="true"
            aria-label="配置网页端额度凭据"
            style={{
              top: 0,
              right: 0,
              bottom: 0,
              left: 'var(--rail)',
              margin: 0,
              background: 'rgba(12, 10, 32, 0.56)',
              backdropFilter: 'blur(8px)',
            }}
            onClick={() => {
              if (!savingCreds) setConfigOpen(false)
            }}
          >
            <div
              className="neko-card flex max-h-[86vh] w-full max-w-[680px] flex-col gap-4 p-5"
              style={{
                background: 'var(--surface-strong)',
                borderColor: 'var(--line-strong)',
                boxShadow: 'var(--shadow-lg)',
              }}
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <div
                    className="flex h-9 w-9 shrink-0 items-center justify-center rounded-2xl"
                    style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                  >
                    <KeyRound className="h-4 w-4" />
                  </div>
                  <div className="min-w-0">
                    <h3 className="m-0 text-[15px] font-extrabold">网页端额度凭据配置</h3>
                    <p className="m-0 mt-0.5 text-[11.5px]" style={{ color: 'var(--muted)' }}>
                      优先读取本机 CLI 登录态；手动凭据仅写入项目根目录 <code className="mono">.env</code>，不写入 config.yaml
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  disabled={savingCreds}
                  onClick={() => setConfigOpen(false)}
                  className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full"
                  style={{
                    padding: 0,
                    background: 'var(--surface-soft)',
                    color: 'var(--ink)',
                    border: '1px solid var(--line)',
                    cursor: 'pointer',
                  }}
                >
                  <X className="h-4 w-4" />
                </button>
              </div>

              <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto pr-1">
                {browserAuthProvider && (
                  <div
                    className="flex items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs"
                    style={{
                      background: 'var(--accent-soft)',
                      color: 'var(--accent)',
                      border: '1px solid rgba(244, 114, 182, 0.35)',
                    }}
                  >
                    <span className="inline-flex items-center gap-2 font-semibold min-w-0">
                      <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
                      <span className="truncate">{browserAuthGuideText}</span>
                    </span>
                    <button
                      type="button"
                      onClick={handleCancelBrowserAuth}
                      className="neko-btn neko-btn-soft shrink-0 py-0.5 px-2.5 text-[11px]"
                    >
                      取消
                    </button>
                  </div>
                )}

                {/* 1. Claude */}
                <div className="neko-subbox space-y-2.5 p-3.5 text-xs">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-baseline gap-2 min-w-0">
                      <span className="text-[13px] font-extrabold whitespace-nowrap">Claude</span>
                      <span className="mono text-[11px] truncate" style={{ color: 'var(--muted)' }}>
                        claude.ai
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        disabled={Boolean(browserAuthProvider)}
                        onClick={() => handleStartBrowserAuth('claude', 'Claude')}
                        className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                        style={{ color: 'var(--accent)' }}
                      >
                        {browserAuthProvider === 'claude' ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Globe className="h-3 w-3" />
                        )}
                        {browserAuthProvider === 'claude' ? '监听中...' : '网页获取'}
                      </button>
                      {credStatus?.claude_session_key_set && (
                        <button
                          type="button"
                          onClick={() => requestClearProvider('claude', 'Claude')}
                          className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                          style={{ color: 'var(--bad)' }}
                        >
                          <Trash2 className="h-3 w-3" /> 清除
                        </button>
                      )}
                    </div>
                  </div>
                  {(credStatus?.claude_auto_detected || credStatus?.claude_session_key_set) && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {credStatus?.claude_auto_detected && (
                        <span
                          className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          <CheckCircle2 className="h-2.5 w-2.5" /> CLI 已自动探测
                        </span>
                      )}
                      {credStatus?.claude_session_key_set && (
                        <span
                          className="mono rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          已保存 · {credStatus.claude_session_hint}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-12">
                    <input
                      type="password"
                      value={claudeKeyInput}
                      onChange={(e) => setClaudeKeyInput(e.target.value)}
                      placeholder={
                        credStatus?.claude_session_key_set
                          ? '留空保留当前凭据，或粘贴新 sessionKey / cURL'
                          : '粘贴 sessionKey、Cookie 或 Copy as cURL'
                      }
                      className="neko-input mono text-[11.5px] sm:col-span-8"
                    />
                    <input
                      value={claudeOrgInput}
                      onChange={(e) => setClaudeOrgInput(e.target.value)}
                      placeholder="Org UUID (可选)"
                      className="neko-input mono text-[11.5px] sm:col-span-4"
                    />
                  </div>
                  <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    自动读取 <code className="mono">~/.claude/.credentials.json</code>；也可点「网页获取」在默认浏览器复制 Cookie / cURL。
                  </div>
                </div>

                {/* 2. ChatGPT / Codex */}
                <div className="neko-subbox space-y-2.5 p-3.5 text-xs">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-baseline gap-2 min-w-0">
                      <span className="text-[13px] font-extrabold whitespace-nowrap">ChatGPT / Codex</span>
                      <span className="mono text-[11px] truncate" style={{ color: 'var(--muted)' }}>
                        chatgpt.com
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        disabled={Boolean(browserAuthProvider)}
                        onClick={() => handleStartBrowserAuth('chatgpt', 'ChatGPT / Codex')}
                        className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                        style={{ color: 'var(--accent)' }}
                      >
                        {browserAuthProvider === 'chatgpt' ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Globe className="h-3 w-3" />
                        )}
                        {browserAuthProvider === 'chatgpt' ? '监听中...' : '网页获取'}
                      </button>
                      {credStatus?.chatgpt_token_set && (
                        <button
                          type="button"
                          onClick={() => requestClearProvider('chatgpt', 'ChatGPT / Codex')}
                          className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                          style={{ color: 'var(--bad)' }}
                        >
                          <Trash2 className="h-3 w-3" /> 清除
                        </button>
                      )}
                    </div>
                  </div>
                  {(credStatus?.chatgpt_auto_detected || credStatus?.chatgpt_token_set) && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {credStatus?.chatgpt_auto_detected && (
                        <span
                          className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          <CheckCircle2 className="h-2.5 w-2.5" /> Codex CLI 已自动探测
                        </span>
                      )}
                      {credStatus?.chatgpt_token_set && (
                        <span
                          className="mono rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          已保存 · {credStatus.chatgpt_token_hint}
                        </span>
                      )}
                    </div>
                  )}
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-12">
                    <input
                      type="password"
                      value={chatgptTokenInput}
                      onChange={(e) => setChatgptTokenInput(e.target.value)}
                      placeholder={
                        credStatus?.chatgpt_token_set
                          ? '留空保留当前凭据，或粘贴新 accessToken / JSON'
                          : '粘贴 accessToken、session JSON 或 cURL'
                      }
                      className="neko-input mono text-[11.5px] sm:col-span-8"
                    />
                    <input
                      value={chatgptAccInput}
                      onChange={(e) => setChatgptAccInput(e.target.value)}
                      placeholder="Account ID (可选)"
                      className="neko-input mono text-[11.5px] sm:col-span-4"
                    />
                  </div>
                  <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    自动读取 <code className="mono">~/.codex/auth.json</code>；也可点「网页获取」在会话页按 <code className="mono">Ctrl+A → Ctrl+C</code> 自动导入。
                  </div>
                </div>

                {/* 3. Gemini */}
                <div className="neko-subbox space-y-2.5 p-3.5 text-xs">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex items-baseline gap-2 min-w-0">
                      <span className="text-[13px] font-extrabold whitespace-nowrap">Gemini</span>
                      <span className="mono text-[11px] truncate" style={{ color: 'var(--muted)' }}>
                        gemini.google.com
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        disabled={Boolean(browserAuthProvider)}
                        onClick={() => handleStartBrowserAuth('gemini', 'Gemini')}
                        className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                        style={{ color: 'var(--accent)' }}
                      >
                        {browserAuthProvider === 'gemini' ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Globe className="h-3 w-3" />
                        )}
                        {browserAuthProvider === 'gemini' ? '监听中...' : '网页获取'}
                      </button>
                      {credStatus?.gemini_cookie_set && (
                        <button
                          type="button"
                          onClick={() => requestClearProvider('gemini', 'Gemini')}
                          className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
                          style={{ color: 'var(--bad)' }}
                        >
                          <Trash2 className="h-3 w-3" /> 清除
                        </button>
                      )}
                    </div>
                  </div>
                  {(credStatus?.gemini_auto_detected || credStatus?.gemini_cookie_set) && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {credStatus?.gemini_auto_detected && (
                        <span
                          className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                        >
                          <CheckCircle2 className="h-2.5 w-2.5" /> Gemini CLI 已自动探测
                        </span>
                      )}
                      {credStatus?.gemini_cookie_set && (
                        <span
                          className="mono rounded-full px-2 py-0.5 text-[10px] font-bold"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          已保存 · {credStatus.gemini_cookie_hint}
                        </span>
                      )}
                    </div>
                  )}
                  <input
                    type="password"
                    value={geminiCookieInput}
                    onChange={(e) => setGeminiCookieInput(e.target.value)}
                    placeholder={
                      credStatus?.gemini_cookie_set
                        ? '留空保留当前 Cookie，或粘贴新 Cookie / Copy as cURL'
                        : '粘贴完整 Cookie 或 Copy as cURL (含 __Secure-1PSID)'
                    }
                    className="neko-input mono w-full text-[11.5px]"
                  />
                  <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                    点「网页获取」在 F12 → Network 复制任意请求的 Cookie / cURL；未配置时自动回退读取 <code className="mono">~/.gemini/oauth_creds.json</code>。
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  disabled={savingCreds}
                  onClick={() => setConfigOpen(false)}
                  className="neko-btn neko-btn-soft py-1.5 px-3.5 text-xs"
                >
                  取消
                </button>
                <button
                  type="button"
                  disabled={savingCreds}
                  onClick={handleSaveCredentials}
                  className="neko-btn neko-btn-primary py-1.5 px-4 text-xs"
                >
                  {savingCreds ? '保存中...' : '保存至 .env 并刷新额度'}
                </button>
              </div>
            </div>
          </div>,
          document.body,
        )}

      <ConfirmModal
        state={confirmState}
        busy={confirmBusy}
        onCancel={() => setConfirmState(null)}
        onConfirm={executeConfirm}
      />
    </>
  )
}
