import { useEffect, useMemo, useRef, useState } from 'react'
import {
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  Wifi,
  XCircle,
} from 'lucide-react'
import type { VisionBridgeSettings, VisionModelItem, VisionTestResult } from '../types'
import { backend } from '../wailsBridge'
import NekoSelect from './NekoSelect'
import type { ConfirmModalState } from './ConfirmModal'

interface Props {
  onNotify: (type: 'ok' | 'err', text: string) => void
  onRequestConfirm: (state: ConfirmModalState) => void
}

interface VisionPreset {
  id: string
  label: string
  provider: 'auto' | 'gemini' | 'openai'
  baseUrl: string
  model: string
  needsKey: boolean
  hint: string
}

const HTTP_PROTO = 'http' + '://'
const HTTPS_PROTO = 'https' + '://'

const VISION_PRESETS: VisionPreset[] = [
  {
    id: 'gemini',
    label: 'Google Gemini',
    provider: 'gemini',
    baseUrl: '',
    model: 'gemini-3.5-flash-lite',
    needsKey: true,
    hint: '官方 Gemini 原生多模态接口，默认留空 Base URL 即可直连（也可填反代地址）',
  },
  {
    id: 'openai',
    label: 'OpenAI 官方',
    provider: 'openai',
    baseUrl: `${HTTPS_PROTO}api.openai.com/v1`,
    model: 'gpt-4o-mini',
    needsKey: true,
    hint: 'OpenAI Chat Completions 多模态视觉协议',
  },
  {
    id: 'openrouter',
    label: 'OpenRouter',
    provider: 'openai',
    baseUrl: `${HTTPS_PROTO}openrouter.ai/api/v1`,
    model: 'google/gemini-2.5-flash',
    needsKey: true,
    hint: 'OpenRouter 聚合多模态视觉模型（支持 Gemini / Claude / GPT-4o）',
  },
  {
    id: 'siliconflow',
    label: '硅基流动 SiliconFlow',
    provider: 'openai',
    baseUrl: `${HTTPS_PROTO}api.siliconflow.cn/v1`,
    model: 'Qwen/Qwen2.5-VL-72B-Instruct',
    needsKey: true,
    hint: '国内高速 OpenAI 兼容视觉模型接入',
  },
  {
    id: 'ollama',
    label: '本地 Ollama VLM',
    provider: 'openai',
    baseUrl: `${HTTP_PROTO}127.0.0.1:11434/v1`,
    model: 'qwen2.5vl:7b',
    needsKey: false,
    hint: '纯本地离线视觉推理，无需 API Key，需先运行 ollama pull qwen2.5vl:7b',
  },
]

export default function VisionBridgeCard({ onNotify, onRequestConfirm }: Props) {
  const [status, setStatus] = useState<VisionBridgeSettings | null>(null)
  const [provider, setProvider] = useState<'auto' | 'gemini' | 'openai'>('auto')
  const [baseUrl, setBaseUrl] = useState('')
  const [model, setModel] = useState('')
  const [apiKeyInput, setApiKeyInput] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [clearKey, setClearKey] = useState(false)

  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<VisionTestResult | null>(null)

  const [remoteModels, setRemoteModels] = useState<VisionModelItem[]>([])
  const [fetchingModels, setFetchingModels] = useState(false)
  const [modelsError, setModelsError] = useState('')
  const [showAllModels, setShowAllModels] = useState(false)
  const autoFetchedRef = useRef(false)

  const fetchModels = async (
    opts?: {
      provider?: string
      baseUrl?: string
      apiKey?: string
      silent?: boolean
    },
  ) => {
    if (!backend.isAvailable()) return
    const p = opts?.provider ?? provider
    const u = (opts?.baseUrl ?? baseUrl).trim()
    const k = (opts?.apiKey ?? apiKeyInput).trim()
    setFetchingModels(true)
    setModelsError('')
    try {
      const res = await backend.listVisionBridgeModels({
        provider: p,
        base_url: u,
        model: '',
        api_key: k,
        clear_api_key: false,
      })
      if (res.ok) {
        setRemoteModels(res.models ?? [])
        setModelsError('')
        if (!opts?.silent) {
          onNotify('ok', `已自动获取 ${res.models.length} 个可用模型 (${res.provider})`)
        }
      } else {
        setRemoteModels([])
        const msg = res.error || '未能获取到可用模型列表'
        setModelsError(msg)
        if (!opts?.silent) {
          onNotify('err', msg)
        }
      }
    } catch (e) {
      setRemoteModels([])
      const msg = String(e)
      setModelsError(msg)
      if (!opts?.silent) {
        onNotify('err', msg)
      }
    } finally {
      setFetchingModels(false)
    }
  }

  const applyFromBackend = (st: VisionBridgeSettings) => {
    setStatus(st)
    const p = st.provider === 'gemini' || st.provider === 'openai' ? st.provider : 'auto'
    setProvider(p)
    setBaseUrl(st.base_url || '')
    setModel(st.model || '')
    setApiKeyInput('')
    setClearKey(false)
  }

  useEffect(() => {
    if (!backend.isAvailable()) return
    backend
      .getVisionBridgeSettings()
      .then((st) => {
        applyFromBackend(st)
        if (st.effective_configured && !autoFetchedRef.current) {
          autoFetchedRef.current = true
          void fetchModels({
            provider: st.provider || 'auto',
            baseUrl: st.base_url || '',
            apiKey: '',
            silent: true,
          })
        }
      })
      .catch(() => {})
  }, [])

  const applyPreset = (preset: VisionPreset) => {
    setProvider(preset.provider)
    setBaseUrl(preset.baseUrl)
    setModel(preset.model)
    setClearKey(false)
    setTestResult(null)
    setRemoteModels([])
    setModelsError('')
    // Auto-fetch immediately for local Ollama or when key is already available for this preset
    if (!preset.needsKey || apiKeyInput.trim() || status?.has_api_key) {
      void fetchModels({
        provider: preset.provider,
        baseUrl: preset.baseUrl,
        apiKey: apiKeyInput.trim(),
        silent: true,
      })
    }
  }

  const handleSave = async () => {
    setSaving(true)
    try {
      const updated = await backend.saveVisionBridgeSettings({
        provider,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKeyInput.trim(),
        clear_api_key: clearKey,
      })
      applyFromBackend(updated)
      onNotify(
        'ok',
        updated.effective_configured
          ? `视觉桥接已保存并热生效：${updated.effective_provider} / ${updated.effective_model}`
          : '视觉桥接配置已保存并热生效（当前为未配置状态，识图将自动回退本地 OCR）',
      )
      if (updated.effective_configured) {
        void fetchModels({
          provider: updated.provider || 'auto',
          baseUrl: updated.base_url || '',
          apiKey: '',
          silent: true,
        })
      } else {
        setRemoteModels([])
        setModelsError('')
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setSaving(false)
    }
  }

  const handleTest = async () => {
    setTesting(true)
    setTestResult(null)
    try {
      const res = await backend.testVisionBridge({
        provider,
        base_url: baseUrl.trim(),
        model: model.trim(),
        api_key: apiKeyInput.trim(),
        clear_api_key: false,
      })
      setTestResult(res)
      if (res.ok) {
        onNotify('ok', `视觉桥接连通成功 (${res.provider} / ${res.model} · ${res.latency_ms}ms)`)
      } else {
        onNotify('err', res.error || '视觉桥接测试未通过，请检查地址、密钥或模型名称')
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setTesting(false)
    }
  }

  const handleReset = () => {
    onRequestConfirm({
      title: '确认重置视觉桥接配置？',
      description:
        '将清除 .env 中的视觉桥接协议、端点地址、模型与对应 API Key（不影响 MCP Token、OAuth 确认码等其他凭据），并立即热同步给引擎。',
      detail: status?.effective_configured
        ? `当前生效：${status.effective_provider} / ${status.effective_model}`
        : '当前未配置视觉桥接',
      confirmLabel: '确认重置',
      tone: 'warn',
      onConfirm: async () => {
        const updated = await backend.clearVisionBridgeSettings()
        applyFromBackend(updated)
        setTestResult(null)
        setRemoteModels([])
        setModelsError('')
        onNotify('ok', '已清空视觉桥接配置并热同步生效')
      },
    })
  }

  const activePresetId = VISION_PRESETS.find(
    (p) =>
      p.provider === provider &&
      (p.baseUrl === baseUrl.trim() || (p.id === 'gemini' && baseUrl.trim() === '')),
  )?.id

  const visionLikelyCount = useMemo(
    () => remoteModels.filter((m) => m.vision_likely).length,
    [remoteModels],
  )
  const hasMixedModels = visionLikelyCount > 0 && visionLikelyCount < remoteModels.length

  const displayedRemoteModels = useMemo(() => {
    if (!hasMixedModels || showAllModels) return remoteModels
    return remoteModels.filter((m) => m.vision_likely)
  }, [remoteModels, hasMixedModels, showAllModels])

  const modelSelectOptions = useMemo(() => {
    const trimmedModel = model.trim()
    if (displayedRemoteModels.length > 0) {
      const remoteList = displayedRemoteModels.map((m) => ({
        value: m.id,
        label: m.label && m.label !== m.id ? `${m.id} (${m.label})` : m.id,
        badge: m.vision_likely && hasMixedModels ? '视觉' : undefined,
      }))
      if (trimmedModel && !remoteList.some((o) => o.value === trimmedModel)) {
        return [{ value: trimmedModel, label: trimmedModel, badge: '当前' }, ...remoteList]
      }
      return remoteList
    }

    // Never fabricate cross-provider fallback models when remote fetch fails or has not run
    const currentEffective =
      provider === (status?.provider || 'auto') && baseUrl.trim() === (status?.base_url || '')
        ? (status?.effective_model || '').trim()
        : ''
    const currentOnly = trimmedModel || currentEffective
    if (currentOnly) {
      return [{ value: currentOnly, label: currentOnly, badge: '当前' }]
    }
    return []
  }, [baseUrl, displayedRemoteModels, hasMixedModels, model, provider, status?.base_url, status?.effective_model, status?.provider])

  const isBusy = saving || testing || fetchingModels

  return (
    <section
      id="tour-settings-vision"
      className="neko-card relative overflow-hidden space-y-3 scroll-mt-3"
    >
      {isBusy && <div className="neko-loading-bar" />}

      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2.5">
          <div
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0 text-[13.5px] font-bold">视觉桥接模型 (Vision Bridge)</h2>
              <span
                className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                style={{
                  background: status?.effective_configured ? 'var(--good-soft)' : 'var(--surface-soft)',
                  color: status?.effective_configured ? 'var(--good)' : 'var(--muted)',
                  border: status?.effective_configured
                    ? '1px solid rgba(14, 165, 122, 0.25)'
                    : '1px solid var(--line)',
                }}
              >
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ background: status?.effective_configured ? 'var(--good)' : 'var(--muted)' }}
                />
                {status?.effective_configured
                  ? `已就绪 · ${status.effective_provider} / ${status.effective_model}`
                  : '未配置（回退本地 WinRT OCR）'}
              </span>
            </div>
            <div className="text-[11.5px] mt-0.5" style={{ color: 'var(--muted)' }}>
              供 <code className="mono">gui_analyze_image</code> 与网页截图纯文本视觉分析调用；密钥隔离写入本地{' '}
              <code className="mono">.env</code>，保存后免重启热生效
            </div>
          </div>
        </div>
      </div>

      {/* Compact Inline Quick Presets */}
      <div className="neko-subbox flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 text-xs">
        <span className="text-[11.5px] font-semibold shrink-0" style={{ color: 'var(--muted)' }}>
          快速预设
        </span>
        <div className="flex flex-wrap items-center gap-1.5">
          {VISION_PRESETS.map((preset) => {
            const active = activePresetId === preset.id
            return (
              <button
                key={preset.id}
                type="button"
                onClick={() => applyPreset(preset)}
                data-tooltip={preset.hint}
                className="rounded-full px-2.5 py-1 text-[11px] font-semibold transition"
                style={{
                  background: active ? 'var(--accent)' : 'var(--surface-strong)',
                  color: active ? '#ffffff' : 'var(--ink)',
                  border: active ? '1px solid transparent' : '1px solid var(--line)',
                  cursor: 'pointer',
                }}
              >
                {preset.label}
              </button>
            )
          })}
        </div>
      </div>

      {/* Unified 2x2 Aligned Form Container */}
      <div className="neko-subbox p-3.5">
        <div className="grid grid-cols-1 gap-x-4 gap-y-3 md:grid-cols-2 text-xs">
          {/* Row 1 Col 1: Provider */}
          <div className="space-y-1.5">
            <div className="flex min-h-[22px] items-center justify-between gap-2">
              <label className="text-[11.5px] font-semibold">接口协议 (Provider)</label>
            </div>
            <NekoSelect<'auto' | 'gemini' | 'openai'>
              value={provider}
              className="w-full"
              onChange={(val) => {
                setProvider(val)
                setTestResult(null)
                setRemoteModels([])
                setModelsError('')
              }}
              ariaLabel="视觉桥接接口协议"
              options={[
                { value: 'auto', label: '自动识别 (Auto)', badge: '默认' },
                { value: 'gemini', label: 'Gemini 原生协议 (generateContent)' },
                { value: 'openai', label: 'OpenAI 兼容协议 (/chat/completions)' },
              ]}
            />
            <div className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
              OpenRouter / 硅基流动 / OneAPI / 本地 Ollama 请选 OpenAI 兼容协议
            </div>
          </div>

          {/* Row 1 Col 2: Base URL */}
          <div className="space-y-1.5">
            <div className="flex min-h-[22px] items-center justify-between gap-2">
              <label className="text-[11.5px] font-semibold">
                API Base URL <span style={{ color: 'var(--muted)', fontWeight: 400 }}>(选填)</span>
              </label>
            </div>
            <input
              value={baseUrl}
              onChange={(e) => {
                setBaseUrl(e.target.value)
                setTestResult(null)
              }}
              placeholder={
                provider === 'gemini'
                  ? '留空直连官方 Gemini，或填自定义反代地址'
                  : `例如 ${HTTPS_PROTO}api.openai.com/v1 或 ${HTTP_PROTO}127.0.0.1:11434/v1`
              }
              className="neko-input mono w-full"
            />
            <div className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
              本地地址（127.0.0.1 / localhost）可免填 API Key 直连 Ollama / vLLM
            </div>
          </div>

          {/* Row 2 Col 1: Model Select */}
          <div className="space-y-1.5">
            <div className="flex min-h-[22px] flex-wrap items-center justify-between gap-1.5">
              <label className="text-[11.5px] font-semibold">视觉模型 (Model)</label>
              <div className="flex items-center gap-1.5">
                {remoteModels.length > 0 && (
                  <span
                    className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                    style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                  >
                    {displayedRemoteModels.length} 个可选
                  </span>
                )}
                {hasMixedModels && (
                  <button
                    type="button"
                    onClick={() => setShowAllModels((v) => !v)}
                    className="text-[10.5px] font-semibold hover:underline"
                    style={{ color: 'var(--muted)', background: 'transparent', border: 0, cursor: 'pointer' }}
                  >
                    {showAllModels ? '仅看视觉' : `全部 (${remoteModels.length})`}
                  </button>
                )}
                <button
                  type="button"
                  disabled={fetchingModels}
                  onClick={() => void fetchModels({ silent: false })}
                  className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-bold transition hover:opacity-90"
                  style={{
                    background: 'var(--accent-soft)',
                    color: 'var(--accent)',
                    border: '1px solid var(--line-strong)',
                    cursor: fetchingModels ? 'wait' : 'pointer',
                  }}
                  data-tooltip="实时请求接口拉取当前密钥/端点支持的可用模型列表"
                >
                  <RefreshCw className={`h-2.5 w-2.5 ${fetchingModels ? 'animate-spin' : ''}`} />
                  {fetchingModels ? '获取中...' : '获取支持模型'}
                </button>
              </div>
            </div>

            <NekoSelect<string>
              value={model.trim() || modelSelectOptions[0]?.value || ''}
              onChange={(val) => {
                setModel(val)
                setTestResult(null)
              }}
              disabled={fetchingModels || modelSelectOptions.length === 0}
              className="w-full"
              ariaLabel="选择视觉桥接模型"
              placeholder={
                fetchingModels
                  ? '正在获取支持模型...'
                  : modelsError
                    ? '拉取失败，请点击右上角「获取支持模型」重试'
                    : '请先点击右上角「获取支持模型」'
              }
              options={modelSelectOptions}
            />
            {modelsError ? (
              <div className="text-[10.5px] leading-snug" style={{ color: 'var(--warn)' }}>
                拉取模型列表失败：{modelsError}
              </div>
            ) : (
              <div className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
                {fetchingModels
                  ? '正在从当前接口拉取可用视觉模型...'
                  : remoteModels.length > 0
                    ? '已同步当前接口支持的模型列表，下拉可直接选择'
                    : '填写密钥或本地地址后，点击右上角「获取支持模型」自动拉取'}
              </div>
            )}
          </div>

          {/* Row 2 Col 2: API Key */}
          <div className="space-y-1.5">
            <div className="flex min-h-[22px] items-center justify-between gap-2">
              <label className="flex items-center gap-1.5 text-[11.5px] font-semibold">
                <KeyRound className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                API Key
              </label>
              {status?.has_api_key && !clearKey && (
                <div className="flex items-center gap-1.5">
                  <span
                    className="mono rounded-full px-2 py-0.5 text-[10px] font-bold"
                    style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                    data-tooltip={`当前密钥来源：${status.api_key_source || '.env'}`}
                  >
                    已存 {status.api_key_masked}
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setClearKey(true)
                      setApiKeyInput('')
                    }}
                    className="text-[10.5px] font-semibold hover:underline"
                    style={{ color: 'var(--bad)', background: 'transparent', border: 0, cursor: 'pointer' }}
                  >
                    清除密钥
                  </button>
                </div>
              )}
              {clearKey && (
                <span className="text-[10.5px] font-semibold" style={{ color: 'var(--warn)' }}>
                  保存时将清除已存密钥（
                  <button
                    type="button"
                    onClick={() => setClearKey(false)}
                    style={{ color: 'var(--accent)', background: 'transparent', border: 0, cursor: 'pointer' }}
                  >
                    撤销
                  </button>
                  ）
                </span>
              )}
            </div>
            <div className="relative">
              <input
                type={showKey ? 'text' : 'password'}
                value={apiKeyInput}
                onChange={(e) => {
                  setApiKeyInput(e.target.value)
                  if (e.target.value.trim()) setClearKey(false)
                  setTestResult(null)
                }}
                placeholder={
                  status?.has_api_key && !clearKey
                    ? '已安全保存，留空保持不变；输入新值可覆盖'
                    : '输入 Gemini / OpenAI 兼容 API Key（本地 Ollama 可留空）'
                }
                className="neko-input mono w-full pr-9"
                autoComplete="off"
              />
              <button
                type="button"
                onClick={() => setShowKey((v) => !v)}
                aria-label={showKey ? '隐藏密钥' : '显示密钥'}
                className="absolute right-2 top-1/2 -translate-y-1/2 rounded-md p-1 transition hover:opacity-80"
                style={{ color: 'var(--muted)', background: 'transparent', border: 0, cursor: 'pointer' }}
              >
                {showKey ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
              </button>
            </div>
            <div className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
              写入 <code className="mono">.env</code> 的 <code className="mono">NEKOPILOT_VISION_API_KEY</code>，不进入{' '}
              <code className="mono">config.yaml</code>
            </div>
          </div>
        </div>
      </div>

      {/* Live Test Feedback */}
      {testResult && (
        <div
          className="rounded-xl px-3.5 py-2.5 text-xs space-y-1"
          style={{
            background: testResult.ok ? 'var(--good-soft)' : 'var(--bad-soft)',
            border: testResult.ok
              ? '1px solid rgba(14, 165, 122, 0.3)'
              : '1px solid rgba(220, 53, 69, 0.3)',
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 font-bold">
            <span
              className="inline-flex items-center gap-1.5"
              style={{ color: testResult.ok ? 'var(--good)' : 'var(--bad)' }}
            >
              {testResult.ok ? (
                <CheckCircle2 className="h-3.5 w-3.5" />
              ) : (
                <XCircle className="h-3.5 w-3.5" />
              )}
              {testResult.ok ? '视觉模型连通测试通过' : '视觉模型连通测试失败'}
            </span>
            <span className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
              {testResult.provider} · {testResult.model} · {testResult.latency_ms} ms
            </span>
          </div>
          <div className="text-[11.5px] leading-relaxed break-all" style={{ color: 'var(--ink)' }}>
            {testResult.ok ? `模型回复：${testResult.analysis}` : testResult.error}
          </div>
        </div>
      )}

      {/* Action Footer */}
      <div
        className="flex flex-wrap items-center justify-between gap-2.5 pt-2.5"
        style={{ borderTop: '1px dashed var(--line)' }}
      >
        <div
          className="flex min-w-0 flex-1 items-center gap-1.5 text-[11px]"
          style={{ color: 'var(--muted)' }}
          data-tooltip={
            status?.effective_base_url
              ? `${status.effective_provider} → ${status.effective_base_url} (${status.effective_model})`
              : undefined
          }
        >
          <span
            className="h-1.5 w-1.5 shrink-0 rounded-full"
            style={{ background: status?.effective_configured ? 'var(--good)' : 'var(--muted)' }}
          />
          <span className="mono truncate">
            {status?.effective_base_url
              ? `${status.effective_provider} → ${status.effective_base_url} (${status.effective_model})`
              : '当前未解析到有效视觉接口，识图将自动回退本地 OCR'}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <button
            type="button"
            disabled={saving || testing}
            onClick={handleReset}
            className="neko-btn neko-btn-soft py-1.5 px-2.5 text-xs"
            style={{ color: 'var(--muted)' }}
          >
            <RotateCcw className="h-3.5 w-3.5" /> 重置清空
          </button>
          <button
            type="button"
            disabled={testing || saving}
            onClick={handleTest}
            className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
            style={{ color: 'var(--accent)' }}
            data-tooltip="使用当前表单参数（含未保存草稿）发送一张 64×32 测试图验证连通性"
          >
            {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Wifi className="h-3.5 w-3.5" />}
            {testing ? '测试中...' : '测试连通性'}
          </button>
          <button
            type="button"
            disabled={saving || testing}
            onClick={handleSave}
            className="neko-btn neko-btn-primary py-1.5 px-3.5 text-xs"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
            {saving ? '保存中...' : '保存并热生效'}
          </button>
        </div>
      </div>
    </section>
  )
}
