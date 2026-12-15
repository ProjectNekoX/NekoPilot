import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  Activity,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Compass,
  Gauge,
  Globe,
  KeyRound,
  Lock,
  MousePointerClick,
  Rocket,
  ShieldAlert,
  Sliders,
  Sparkles,
  Terminal,
  X,
  Zap,
} from 'lucide-react'
import type { GuideTabKey } from './UsageGuideModal'

export interface TourStep {
  id: string
  tab: GuideTabKey
  tabLabel: string
  targetSelector: string
  title: string
  description: string
  highlights: string[]
  actionHint: string
  icon: typeof Rocket
  preferredPlacement?: 'bottom' | 'top' | 'right' | 'left'
  spotlightPadding?: number
}

const TOUR_STEPS: TourStep[] = [
  {
    id: 'hero-command',
    tab: 'dashboard',
    tabLabel: '总览',
    targetSelector: '#tour-hero-command',
    title: '核心控制台与 MCP 端点',
    description: '实时展示本地 MCP 核心引擎运行状态、放行/拦截统计以及当前对外生效的接入地址。',
    highlights: [
      '自动优先展示活跃的公网 HTTPS 地址，未开隧道时显示本机 8765 端点',
      '支持一键启停、热重启引擎，随时切换严格沙箱或急停锁定态',
    ],
    actionHint: '点击 MCP 地址右侧的复制图标即可拿到接入端点，直接填入 ChatGPT / Gemini / Claude。',
    icon: Rocket,
    preferredPlacement: 'bottom',
    spotlightPadding: 4,
  },
  {
    id: 'web-quota',
    tab: 'dashboard',
    tabLabel: '总览',
    targetSelector: '#tour-web-quota',
    title: '网页端额度实时监控',
    description: '统一追踪 Claude、ChatGPT Codex 与 Gemini 网页端多窗口用量与重置倒计时。',
    highlights: [
      '支持 5 小时 / 7 天 / 30 天动态多窗口解析，可切换「已用 % / 剩余 %」视图并每 30 秒自动轮询同步',
      '内置 Gemini Cookie 自动续期保活与实时同步动效，凭据加密隔离保存在本地 .env',
    ],
    actionHint: '点击卡片右下角「网页获取」在默认浏览器复制凭据，NekoPilot 会自动捕获并切回窗口。',
    icon: Gauge,
    preferredPlacement: 'bottom',
    spotlightPadding: 4,
  },
  {
    id: 'credentials-row',
    tab: 'dashboard',
    tabLabel: '总览',
    targetSelector: '#tour-credentials-row',
    title: '访问凭证与客户端接入片段',
    description: '左侧集中管理主 Bearer Token 与管理面遥测，右侧一键生成多协议标准配置。',
    highlights: [
      '静态主 Token 支持显隐、一键复制与安全轮换，8766 管理口物理隔离仅限本机',
      '同步提供 Streamable HTTP 与 SSE 两套标准 MCP 客户端 JSON 接入片段',
    ],
    actionHint: '使用本地 MCP 客户端时可直接切到 HTTP / SSE 复制 JSON；若需重置凭证可点「轮换 Token」。',
    icon: KeyRound,
    preferredPlacement: 'top',
    spotlightPadding: 4,
  },
  {
    id: 'oauth-section',
    tab: 'dashboard',
    tabLabel: '总览',
    targetSelector: '#neko-oauth-section',
    title: 'OAuth 2.1 动态确认码与信任设备',
    description: '为云端 Web 智能体提供 PKCE S256 授权校验与新设备本机二次确认（2FA）。',
    highlights: [
      '6 位动态确认码每 60 秒自动轮换（含 15 秒宽限期、用后即焚与防爆破锁定）',
      '首次连接的新设备会在桌面端弹出二次确认窗，下方信任名单支持备注与一键吊销',
    ],
    actionHint: '云端智能体弹出网页授权页时，核对此处 6 位确认码即可安全放行；拒绝无需填码。',
    icon: ShieldAlert,
    preferredPlacement: 'top',
    spotlightPadding: 4,
  },
  {
    id: 'sandbox-turbo',
    tab: 'sandbox',
    tabLabel: '沙箱策略',
    targetSelector: '#tour-sandbox-turbo',
    title: '严格沙箱与 Turbo 双轨模式',
    description: '默认启用严格白名单沙箱隔离，也可按需解锁 Turbo 完全权限模式。',
    highlights: [
      '严格模式下仅允许操作白名单目录、预设终端命令与指定窗口，杜绝越权访问',
      '开启 Turbo 模式后鉴权、实时审计、高危指令反混淆拦截与急停热键依然全程护航',
    ],
    actionHint: '仅在完全信任当前会话时再开启 Turbo，日常开发建议保持默认严格沙箱保护。',
    icon: Zap,
    preferredPlacement: 'bottom',
    spotlightPadding: 4,
  },
  {
    id: 'sandbox-modules',
    tab: 'sandbox',
    tabLabel: '沙箱策略',
    targetSelector: '#tour-sandbox-modules',
    title: '五大核心能力模块精细管控',
    description: '可独立开关并按工具粒度配置「文件系统、终端命令、桌面操控、系统管理、网页自动化」。',
    highlights: [
      '桌面操控：后台静默操控、深色自适应 OCR、视觉桥接、锁屏拦截与单次批量微动作',
      '网页自动化：原生 CDP 托管 Edge/Chrome、@eN 语义快照与域名白/黑名单（永久隔离 8766 管理面）',
    ],
    actionHint: '向下滚动可逐项配置终端高危拦截、GUI 后台模式、浏览器域名策略与提权开关，改完点击「保存并重启生效」。',
    icon: Sliders,
    preferredPlacement: 'bottom',
    spotlightPadding: 4,
  },
  {
    id: 'tunnel-external',
    tab: 'tunnel',
    tabLabel: '公网隧道',
    targetSelector: '#tour-tunnel-external',
    title: '公网安全隧道与一键探测',
    description: '安全暴露 8765 数据面供云端智能体回调，8766 管理面永远不会暴露到公网。',
    highlights: [
      '一键「扫描本机隧道」自动探测 cpolar / ngrok / FRP 并汇总外部来访 IP 与网段',
      '下方支持一键启停内置 Cloudflare Quick/Named Tunnel 或 FRP，自带结构化日志与 QUIC 诊断',
    ],
    actionHint: '填入或回填公网 HTTPS 地址并保存后，将自动联动放行 Host 白名单并同步更新总览端点。',
    icon: Globe,
    preferredPlacement: 'bottom',
    spotlightPadding: 4,
  },
  {
    id: 'audit-tabs',
    tab: 'audit',
    tabLabel: '实时审计',
    targetSelector: '#tour-audit-tabs',
    title: '审计流水、改动 Diff 与一键回滚',
    description: '每一次远端调用与文件改动都有迹可循，发现异常可随时追溯并秒级恢复。',
    highlights: [
      '「审计流水」按天归档查询（侧边栏实时展示当日真实总条数）；「文件改动」提供满高红删绿增 Diff 与快照一键回滚',
      '「回收站」一键还原/彻底删除/清空；「Git 改动」支持图片对比及大提交按文件双层懒加载 Diff',
    ],
    actionHint: '日常让 AI 改代码后，推荐切到「文件改动」或「Git 改动」核对变更并标记通过。',
    icon: Activity,
    preferredPlacement: 'bottom',
    spotlightPadding: 6,
  },
  {
    id: 'engine-console',
    tab: 'logs',
    tabLabel: '引擎日志',
    targetSelector: '#tour-engine-console',
    title: '结构化引擎日志与实时异常提醒',
    description: '以时间、等级徽标与来源标签清晰呈现工具执行、HTTP 请求与系统告警。',
    highlights: [
      '支持按关键词、工具调用、INFO 与异常快速筛选，悬停任意行即可一键复制原始日志',
      '任意页面出现拦截或报错时，侧边栏与顶栏会自动弹出脉冲异常提醒，点击直达排查',
    ],
    actionHint: '遇到连接异常或工具被拦时，优先切到「异常」筛选定位状态码与错误原因。',
    icon: Terminal,
    preferredPlacement: 'top',
    spotlightPadding: 4,
  },
  {
    id: 'settings-vision',
    tab: 'settings',
    tabLabel: '设置',
    targetSelector: '#tour-settings-vision',
    title: '视觉桥接模型 (Vision Bridge)',
    description: '在设置面板即可一站式接入多模态视觉模型，让不支持图片的 Web 智能体也能看懂屏幕与截图。',
    highlights: [
      '内置 Gemini / OpenAI / OpenRouter / 硅基流动 / 本地 Ollama 5 套预设，自动拉取接口支持的模型列表',
      '支持未保存草稿在线连通测试与免重启热生效，API Key 严格隔离保存在本地 .env',
    ],
    actionHint: '选好预设并填入密钥（本地 Ollama 免密钥）后，点「获取支持模型」选模型，再点「测试连通性」与「保存并热生效」。',
    icon: Sparkles,
    preferredPlacement: 'top',
    spotlightPadding: 4,
  },
  {
    id: 'settings-updates',
    tab: 'settings',
    tabLabel: '设置',
    targetSelector: '#tour-settings-updates',
    title: '软件自动更新与版本检查',
    description: '支持启动自动巡检与定时检查 GitHub Releases，可选后台静默下载、SHA256 校验并一键热替重启。',
    highlights: [
      '支持官方 Release 压缩包/单文件升级（防 Zip Slip + SHA256 校验），也支持 Git 源码仓库拉取构建',
      '升级全程硬编码保护 config.yaml、.env、logs 与 .cache，右键系统托盘亦可随时检查更新',
    ],
    actionHint: '点击「立即检查更新」查看远端最新版本；有新版本时顶部状态栏与底部版本号也会自动亮起提醒。',
    icon: Sparkles,
    preferredPlacement: 'top',
    spotlightPadding: 4,
  },
  {
    id: 'panic-footer',
    tab: 'settings',
    tabLabel: '设置与安全',
    targetSelector: '#tour-sidebar-panic',
    title: '托盘自启与全局一键急停',
    description: '在设置页可配置管理员免 UAC 自启、托盘常驻、明暗主题与 .cache 一键清理。',
    highlights: [
      '开启「默认管理员模式」后可免弹窗启动提权应用，并突破 UIPI 操控高权限窗口',
      '底部「一键急停」或全局热键 Ctrl + Alt + Shift + K 可在任何瞬间阻断全部远端请求',
    ],
    actionHint: '点击版本号可随时查阅更新日志；需要重新回顾引导时点击右上角指南针图标即可。',
    icon: ShieldAlert,
    preferredPlacement: 'right',
    spotlightPadding: 6,
  },
]

interface RectBox {
  top: number
  left: number
  width: number
  height: number
}

interface Props {
  open: boolean
  initialStep?: number
  currentTab: GuideTabKey
  onSelectTab: (tab: GuideTabKey) => void
  onClose: (completed?: boolean) => void
}

const CARD_WIDTH = 396
const CARD_EST_HEIGHT = 290
const VIEW_MARGIN = 14

export default function InteractiveTour({
  open,
  initialStep = 0,
  currentTab,
  onSelectTab,
  onClose,
}: Props) {
  const [stepIdx, setStepIdx] = useState(initialStep)
  const [targetRect, setTargetRect] = useState<RectBox | null>(null)
  const [viewport, setViewport] = useState<{ w: number; h: number }>(() => ({
    w: window.innerWidth,
    h: window.innerHeight,
  }))
  const [cardSize, setCardSize] = useState<{ w: number; h: number }>({
    w: CARD_WIDTH,
    h: CARD_EST_HEIGHT,
  })
  const cardRef = useRef<HTMLDivElement | null>(null)

  const step = TOUR_STEPS[Math.max(0, Math.min(stepIdx, TOUR_STEPS.length - 1))]

  useEffect(() => {
    if (open) {
      setStepIdx(Math.max(0, Math.min(initialStep, TOUR_STEPS.length - 1)))
    }
  }, [open, initialStep])

  // Keep underlying page non-focusable and cleanly switch to the step's tab
  useEffect(() => {
    if (!open) return
    if (document.activeElement instanceof HTMLElement) {
      document.activeElement.blur()
    }
    if (currentTab !== step.tab) {
      onSelectTab(step.tab)
    }
  }, [open, step.tab, currentTab, onSelectTab])

  const measureTarget = useCallback(
    (scrollIntoPosition = false) => {
      if (!open) return false
      const vw = window.innerWidth
      const vh = window.innerHeight
      setViewport({ w: vw, h: vh })

      const el = document.querySelector(step.targetSelector) as HTMLElement | null
      if (!el) return false

      const scrollContainer = document.querySelector('.neko-scroll-area') as HTMLElement | null
      const inScrollArea = Boolean(scrollContainer && scrollContainer.contains(el))

      if (scrollIntoPosition && scrollContainer && inScrollArea) {
        const cRect = scrollContainer.getBoundingClientRect()
        const eRect = el.getBoundingClientRect()
        const relTop = scrollContainer.scrollTop + (eRect.top - cRect.top)
        const availH = cRect.height
        let desiredTop = relTop - 12

        if (step.preferredPlacement === 'top') {
          // Leave maximum room above target so the floating card never overlaps it
          const roomAbove = Math.min(320, Math.max(220, availH - eRect.height - 20))
          desiredTop = Math.max(0, relTop - roomAbove)
        } else {
          // Leave maximum room below target
          desiredTop = Math.max(0, relTop - 14)
        }
        scrollContainer.scrollTop = desiredTop
      }

      const r = el.getBoundingClientRect()
      if (r.width <= 0 || r.height <= 0) return false

      const pad = step.spotlightPadding ?? 4
      let minTop = 4
      let maxBottom = vh - 4
      let minLeft = 4
      let maxRight = vw - 4

      // Clamp spotlight cleanly inside the visible scroll viewport so it never bleeds over the topbar
      if (scrollContainer && inScrollArea) {
        const cRect = scrollContainer.getBoundingClientRect()
        minTop = Math.max(minTop, cRect.top + 2)
        maxBottom = Math.min(maxBottom, cRect.bottom - 2)
        minLeft = Math.max(minLeft, cRect.left + 2)
        maxRight = Math.min(maxRight, cRect.right - 2)
      }

      const top = Math.max(minTop, Math.min(maxBottom - 24, r.top - pad))
      const left = Math.max(minLeft, Math.min(maxRight - 24, r.left - pad))
      const right = Math.min(maxRight, r.right + pad)
      const bottom = Math.min(maxBottom, r.bottom + pad)

      setTargetRect({
        top: Math.round(top),
        left: Math.round(left),
        width: Math.max(24, Math.round(right - left)),
        height: Math.max(24, Math.round(bottom - top)),
      })
      return true
    },
    [open, step.targetSelector, step.spotlightPadding, step.preferredPlacement],
  )

  useEffect(() => {
    if (!open) {
      setTargetRect(null)
      return
    }

    let cancelled = false
    let retryTimer: number | null = null
    let settleTimer: number | null = null
    let ro: ResizeObserver | null = null

    const attachObserver = () => {
      const el = document.querySelector(step.targetSelector)
      if (!el || typeof ResizeObserver === 'undefined') return
      ro = new ResizeObserver(() => {
        if (!cancelled) measureTarget(false)
      })
      ro.observe(el)
    }

    const attempt = (n: number) => {
      if (cancelled) return
      const found = measureTarget(true)
      if (!found && n < 16) {
        retryTimer = window.setTimeout(() => attempt(n + 1), 40)
        return
      }
      attachObserver()
      // One extra settle pass in case async child data changed card height right after tab switch
      settleTimer = window.setTimeout(() => {
        if (!cancelled) measureTarget(true)
      }, 140)
    }

    const rafId = window.requestAnimationFrame(() => attempt(0))

    const onResize = () => measureTarget(true)
    window.addEventListener('resize', onResize)

    return () => {
      cancelled = true
      window.cancelAnimationFrame(rafId)
      if (retryTimer !== null) window.clearTimeout(retryTimer)
      if (settleTimer !== null) window.clearTimeout(settleTimer)
      if (ro) ro.disconnect()
      window.removeEventListener('resize', onResize)
    }
  }, [open, step.id, currentTab, measureTarget])

  useLayoutEffect(() => {
    if (!open || !cardRef.current) return
    const r = cardRef.current.getBoundingClientRect()
    if (r.width > 0 && r.height > 0) {
      setCardSize({ w: Math.round(r.width), h: Math.round(r.height) })
    }
  }, [open, stepIdx, targetRect])

  // Keyboard navigation during read-only tour (capture phase blocks accidental underlying hotkeys)
  useEffect(() => {
    if (!open) return
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        onClose(false)
        return
      }
      if (e.key === 'ArrowRight' || e.key === 'Enter') {
        e.preventDefault()
        e.stopPropagation()
        setStepIdx((cur) => {
          if (cur >= TOUR_STEPS.length - 1) {
            onClose(true)
            return cur
          }
          return cur + 1
        })
        return
      }
      if (e.key === 'ArrowLeft') {
        e.preventDefault()
        e.stopPropagation()
        setStepIdx((cur) => Math.max(0, cur - 1))
        return
      }
      if (e.key === 'Tab' || e.key === ' ' || e.key === 'PageDown' || e.key === 'PageUp') {
        e.preventDefault()
        e.stopPropagation()
      }
    }
    window.addEventListener('keydown', handleKey, true)
    const blockScroll = (e: Event) => {
      e.preventDefault()
    }
    window.addEventListener('wheel', blockScroll, { passive: false, capture: true })
    window.addEventListener('touchmove', blockScroll, { passive: false, capture: true })
    return () => {
      window.removeEventListener('keydown', handleKey, true)
      window.removeEventListener('wheel', blockScroll, true)
      window.removeEventListener('touchmove', blockScroll, true)
    }
  }, [open, onClose])

  if (!open) return null

  const vw = viewport.w
  const vh = viewport.h
  const cw = Math.min(cardSize.w || CARD_WIDTH, vw - VIEW_MARGIN * 2)
  const ch = cardSize.h || CARD_EST_HEIGHT

  // Compute smart non-overlapping card position around targetRect
  let cardTop = Math.max(VIEW_MARGIN, Math.round((vh - ch) / 2))
  let cardLeft = Math.max(VIEW_MARGIN, Math.round((vw - cw) / 2))

  if (targetRect) {
    const gap = 14
    const tBottom = targetRect.top + targetRect.height
    const tRight = targetRect.left + targetRect.width
    const spaceBelow = vh - tBottom - VIEW_MARGIN
    const spaceAbove = targetRect.top - VIEW_MARGIN
    const spaceRight = vw - tRight - VIEW_MARGIN
    const spaceLeft = targetRect.left - VIEW_MARGIN

    const order: Array<'bottom' | 'top' | 'right' | 'left'> = []
    if (step.preferredPlacement) order.push(step.preferredPlacement)
    for (const p of ['bottom', 'top', 'right', 'left'] as const) {
      if (!order.includes(p)) order.push(p)
    }

    let placed = false
    for (const pos of order) {
      if (pos === 'bottom' && spaceBelow >= ch + gap) {
        cardTop = tBottom + gap
        cardLeft = targetRect.left + targetRect.width / 2 - cw / 2
        placed = true
        break
      }
      if (pos === 'top' && spaceAbove >= ch + gap) {
        cardTop = targetRect.top - ch - gap
        cardLeft = targetRect.left + targetRect.width / 2 - cw / 2
        placed = true
        break
      }
      if (pos === 'right' && spaceRight >= cw + gap) {
        cardLeft = tRight + gap
        cardTop = targetRect.top + targetRect.height / 2 - ch / 2
        placed = true
        break
      }
      if (pos === 'left' && spaceLeft >= cw + gap) {
        cardLeft = targetRect.left - cw - gap
        cardTop = targetRect.top + targetRect.height / 2 - ch / 2
        placed = true
        break
      }
    }

    if (!placed) {
      // Target fills most of viewport: anchor cleanly to bottom-right or top-right corner
      // on whichever half has more vertical breathing room so the header/key content stays visible.
      if (spaceAbove >= spaceBelow) {
        cardTop = VIEW_MARGIN + 36
      } else {
        cardTop = vh - ch - VIEW_MARGIN
      }
      cardLeft = vw - cw - VIEW_MARGIN - 8
    }

    cardLeft = Math.max(VIEW_MARGIN, Math.min(vw - cw - VIEW_MARGIN, Math.round(cardLeft)))
    cardTop = Math.max(VIEW_MARGIN, Math.min(vh - ch - VIEW_MARGIN, Math.round(cardTop)))
  }

  const Icon = step.icon
  const isFirst = stepIdx === 0
  const isLast = stepIdx === TOUR_STEPS.length - 1

  const blockUnderlyingEvent = (e: React.SyntheticEvent) => {
    e.preventDefault()
    e.stopPropagation()
  }

  return createPortal(
    <div aria-live="polite" role="dialog" aria-modal="true" aria-label={`操作引导：${step.title}`}>
      {/* Seamless SVG Spotlight Overlay + Full-Window Read-Only Click/Scroll Shield */}
      <div
        className="neko-tour-overlay"
        onClick={blockUnderlyingEvent}
        onMouseDown={blockUnderlyingEvent}
        onDoubleClick={blockUnderlyingEvent}
        onContextMenu={blockUnderlyingEvent}
        onWheel={blockUnderlyingEvent}
      >
        <svg
          width={vw}
          height={vh}
          viewBox={`0 0 ${vw} ${vh}`}
          style={{ display: 'block', width: '100%', height: '100%' }}
          aria-hidden="true"
        >
          <defs>
            <mask id="neko-tour-spotlight-mask">
              <rect x="0" y="0" width={vw} height={vh} fill="white" />
              {targetRect && (
                <rect
                  x={targetRect.left}
                  y={targetRect.top}
                  width={targetRect.width}
                  height={targetRect.height}
                  rx="14"
                  ry="14"
                  fill="black"
                />
              )}
            </mask>
          </defs>
          <rect
            x="0"
            y="0"
            width={vw}
            height={vh}
            fill="rgba(16, 10, 32, 0.54)"
            mask="url(#neko-tour-spotlight-mask)"
          />
        </svg>
      </div>

      {/* Crisp Luminous Spotlight Border Ring */}
      {targetRect && (
        <div
          className="neko-tour-ring"
          style={{
            top: targetRect.top,
            left: targetRect.left,
            width: targetRect.width,
            height: targetRect.height,
          }}
        />
      )}

      {/* Floating Frosted Glass Tour Card (Only Interactive Surface During Tour) */}
      <div
        ref={cardRef}
        key={step.id}
        className="neko-tour-card space-y-3"
        style={{ top: cardTop, left: cardLeft }}
        onClick={(e) => e.stopPropagation()}
        onMouseDown={(e) => e.stopPropagation()}
      >
        {/* Top Row: Step badge + Tab chip + Read-only lock pill + Close */}
        <div className="flex items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <span
              className="mono inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[10.5px] font-extrabold text-white"
              style={{
                background: 'linear-gradient(135deg, var(--accent), var(--accent-2))',
                boxShadow: '0 3px 10px rgba(226, 88, 141, 0.28)',
              }}
            >
              <Compass className="h-3 w-3" />
              {stepIdx + 1} / {TOUR_STEPS.length}
            </span>
            <span
              className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
              style={{
                background: 'var(--surface-soft)',
                color: 'var(--muted)',
                border: '1px solid var(--line)',
              }}
            >
              {step.tabLabel}
            </span>
            <span
              className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-semibold"
              style={{
                background: 'var(--surface-soft)',
                color: 'var(--muted)',
                border: '1px solid var(--line)',
              }}
              data-tooltip="引导期间底层界面已锁定只读，避免误触操作"
            >
              <Lock className="h-2.5 w-2.5" /> 只读引导
            </span>
          </div>

          <button
            type="button"
            onClick={() => onClose(false)}
            className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full transition hover:brightness-110"
            style={{
              background: 'var(--surface-soft)',
              color: 'var(--muted)',
              border: '1px solid var(--line)',
              cursor: 'pointer',
              padding: 0,
            }}
            data-tooltip="退出操作引导 (Esc)"
            aria-label="退出操作引导"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>

        {/* Title & Summary */}
        <div className="flex items-start gap-2.5">
          <div
            className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
            style={{
              background: 'var(--accent-soft)',
              color: 'var(--accent)',
              border: '1px solid var(--line)',
            }}
          >
            <Icon className="h-4 w-4" />
          </div>
          <div className="min-w-0 flex-1 space-y-1">
            <h4 className="m-0 text-[14px] font-extrabold tracking-tight" style={{ color: 'var(--ink)' }}>
              {step.title}
            </h4>
            <p className="m-0 text-[12px] leading-relaxed" style={{ color: 'var(--muted)' }}>
              {step.description}
            </p>
          </div>
        </div>

        {/* Feature Highlights */}
        <ul className="m-0 list-none space-y-1.5 p-0 text-[11.5px] leading-relaxed">
          {step.highlights.map((item, idx) => (
            <li key={idx} className="flex items-start gap-2" style={{ color: 'var(--ink)' }}>
              <span
                aria-hidden="true"
                className="mt-[7px] h-1.5 w-1.5 shrink-0 rounded-full"
                style={{ background: 'linear-gradient(135deg, var(--accent), var(--accent-2))' }}
              />
              <span className="min-w-0 flex-1">{item}</span>
            </li>
          ))}
        </ul>

        {/* Action Tip Callout */}
        <div
          className="flex items-start gap-2 rounded-xl px-3 py-2 text-[11.5px] leading-relaxed"
          style={{
            background:
              'linear-gradient(105deg, rgba(226, 88, 141, 0.08), rgba(168, 85, 247, 0.07), rgba(96, 165, 250, 0.07))',
            border: '1px solid var(--line-strong)',
            color: 'var(--ink)',
          }}
        >
          <MousePointerClick
            className="mt-0.5 h-3.5 w-3.5 shrink-0"
            style={{ color: 'var(--accent)' }}
          />
          <span>
            <strong style={{ color: 'var(--accent)' }}>操作提示：</strong>
            {step.actionHint}
          </span>
        </div>

        {/* Footer: Progress Dots + Step Buttons */}
        <div
          className="flex items-center justify-between gap-2 pt-2"
          style={{ borderTop: '1px solid var(--line)' }}
        >
          <div className="flex items-center gap-1">
            {TOUR_STEPS.map((s, idx) => (
              <button
                key={s.id}
                type="button"
                onClick={() => setStepIdx(idx)}
                className="h-1.5 rounded-full transition-all"
                style={{
                  width: idx === stepIdx ? 16 : 6,
                  background:
                    idx === stepIdx
                      ? 'var(--accent)'
                      : idx < stepIdx
                        ? 'var(--good)'
                        : 'var(--line-strong)',
                  border: 0,
                  padding: 0,
                  cursor: 'pointer',
                }}
                aria-label={`跳至第 ${idx + 1} 步：${s.title}`}
              />
            ))}
          </div>

          <div className="flex items-center gap-1.5">
            {!isFirst && (
              <button
                type="button"
                onClick={() => setStepIdx((c) => Math.max(0, c - 1))}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11.5px]"
              >
                <ChevronLeft className="h-3.5 w-3.5" /> 上一步
              </button>
            )}
            {!isLast ? (
              <button
                type="button"
                onClick={() => setStepIdx((c) => Math.min(TOUR_STEPS.length - 1, c + 1))}
                className="neko-btn neko-btn-primary py-1 px-3 text-[11.5px]"
              >
                下一步 <ChevronRight className="h-3.5 w-3.5" />
              </button>
            ) : (
              <button
                type="button"
                onClick={() => onClose(true)}
                className="neko-btn neko-btn-primary py-1 px-3 text-[11.5px]"
              >
                <CheckCircle2 className="h-3.5 w-3.5" /> 完成引导
              </button>
            )}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  )
}
