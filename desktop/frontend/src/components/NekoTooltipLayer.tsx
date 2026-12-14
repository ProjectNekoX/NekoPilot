import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

type Placement = 'top' | 'bottom'

interface ActiveTip {
  target: HTMLElement
  title?: string
  text: string
  preferred?: Placement
  maxWidth?: number
}

interface TipLayout {
  left: number
  top: number
  placement: Placement
  arrowLeft: number
  ready: boolean
}

const VIEWPORT_PAD = 12
const GAP = 10

function extractTooltipTarget(start: EventTarget | null): HTMLElement | null {
  let node = start instanceof HTMLElement ? start : null
  while (node && node !== document.body && node !== document.documentElement) {
    // Auto-upgrade any stray native `title` attribute so the OS/WebView2 tooltip never pops up
    if (node.hasAttribute('title')) {
      const rawTitle = node.getAttribute('title') || ''
      node.removeAttribute('title')
      if (rawTitle.trim()) {
        node.setAttribute('data-tooltip', rawTitle.trim())
      }
    }
    const tip = node.getAttribute('data-tooltip')
    if (tip && tip.trim()) {
      return node
    }
    node = node.parentElement
  }
  return null
}

function visualTextWidth(s: string): number {
  let w = 0
  for (const ch of s) {
    w += ch.charCodeAt(0) > 0x7f ? 2 : 1
  }
  return w
}

function readTipPayload(el: HTMLElement): { title?: string; text: string } {
  const title = (el.getAttribute('data-tooltip-title') || '').trim() || undefined
  // Support literal "\n" escapes in HTML attributes as well as real newlines
  const raw = (el.getAttribute('data-tooltip') || '').replace(/\\n/g, '\n').trim()
  return { title, text: raw }
}

/**
 * Global custom glassmorphic tooltip layer for NekoPilot.
 * Usage anywhere in the app:
 *   - Short tooltip: `data-tooltip="提示文字"`
 *   - Rich tooltip:  `data-tooltip-title="标题"` + `data-tooltip="• 要点一\n• 要点二\n注：补充说明"`
 *   - Optional: `data-tooltip-pos="top|bottom"`, `data-tooltip-max-width="320"`
 */
export default function NekoTooltipLayer() {
  const [active, setActive] = useState<ActiveTip | null>(null)
  const [visible, setVisible] = useState(false)
  const [layout, setLayout] = useState<TipLayout>({
    left: -9999,
    top: -9999,
    placement: 'top',
    arrowLeft: 20,
    ready: false,
  })

  const tipRef = useRef<HTMLDivElement | null>(null)
  const showTimerRef = useRef<number | null>(null)
  const hideTimerRef = useRef<number | null>(null)
  const activeTargetRef = useRef<HTMLElement | null>(null)
  const isVisibleRef = useRef(false)

  const clearTimers = useCallback(() => {
    if (showTimerRef.current !== null) {
      window.clearTimeout(showTimerRef.current)
      showTimerRef.current = null
    }
    if (hideTimerRef.current !== null) {
      window.clearTimeout(hideTimerRef.current)
      hideTimerRef.current = null
    }
  }, [])

  const hideNow = useCallback(() => {
    clearTimers()
    activeTargetRef.current = null
    isVisibleRef.current = false
    setVisible(false)
    setActive(null)
  }, [clearTimers])

  const scheduleHide = useCallback(() => {
    clearTimers()
    hideTimerRef.current = window.setTimeout(() => {
      activeTargetRef.current = null
      isVisibleRef.current = false
      setVisible(false)
      setActive(null)
    }, 85)
  }, [clearTimers])

  const showForElement = useCallback(
    (el: HTMLElement) => {
      const { text } = readTipPayload(el)
      if (!text) {
        scheduleHide()
        return
      }
      const posAttr = el.getAttribute('data-tooltip-pos')
      const preferred: Placement | undefined =
        posAttr === 'top' || posAttr === 'bottom' ? posAttr : undefined
      const maxWidthAttr = Number(el.getAttribute('data-tooltip-max-width') || 0)
      const maxWidth = maxWidthAttr > 80 ? maxWidthAttr : undefined

      clearTimers()
      activeTargetRef.current = el

      const commit = () => {
        if (activeTargetRef.current !== el || !document.contains(el)) return
        const latest = readTipPayload(el)
        if (!latest.text) {
          hideNow()
          return
        }
        isVisibleRef.current = true
        setActive({ target: el, title: latest.title, text: latest.text, preferred, maxWidth })
        setVisible(true)
      }

      // Show immediately if switching between adjacent tooltips; slight delay on fresh hover
      if (isVisibleRef.current) {
        commit()
      } else {
        showTimerRef.current = window.setTimeout(commit, 150)
      }
    },
    [clearTimers, hideNow, scheduleHide],
  )

  const computeLayout = useCallback(() => {
    if (!active || !tipRef.current || !document.contains(active.target)) return
    const targetRect = active.target.getBoundingClientRect()
    if (targetRect.width === 0 && targetRect.height === 0) {
      hideNow()
      return
    }
    const tipRect = tipRef.current.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight

    const spaceAbove = targetRect.top - VIEWPORT_PAD
    const spaceBelow = vh - targetRect.bottom - VIEWPORT_PAD

    let placement: Placement = active.preferred ?? 'top'
    if (placement === 'top' && spaceAbove < tipRect.height + GAP && spaceBelow > spaceAbove) {
      placement = 'bottom'
    } else if (placement === 'bottom' && spaceBelow < tipRect.height + GAP && spaceAbove > spaceBelow) {
      placement = 'top'
    }

    const triggerCenterX = targetRect.left + targetRect.width / 2
    let left = triggerCenterX - tipRect.width / 2
    left = Math.max(VIEWPORT_PAD, Math.min(left, vw - tipRect.width - VIEWPORT_PAD))

    let top =
      placement === 'top'
        ? targetRect.top - tipRect.height - GAP
        : targetRect.bottom + GAP
    top = Math.max(VIEWPORT_PAD, Math.min(top, vh - tipRect.height - VIEWPORT_PAD))

    const rawArrow = triggerCenterX - left
    const arrowLeft = Math.max(16, Math.min(rawArrow, tipRect.width - 16))

    setLayout({ left, top, placement, arrowLeft, ready: true })
  }, [active, hideNow])

  useLayoutEffect(() => {
    if (!visible || !active) return
    computeLayout()
  }, [visible, active, computeLayout])

  useEffect(() => {
    const onPointerOver = (e: PointerEvent) => {
      const target = extractTooltipTarget(e.target)
      if (!target) {
        if (activeTargetRef.current) scheduleHide()
        return
      }
      if (target === activeTargetRef.current && isVisibleRef.current) {
        // Keep text in sync if React updated data-tooltip dynamically while hovered
        const latest = readTipPayload(target)
        if (latest.text) {
          setActive((prev) =>
            prev && (prev.text !== latest.text || prev.title !== latest.title)
              ? { ...prev, title: latest.title, text: latest.text }
              : prev,
          )
        }
        return
      }
      showForElement(target)
    }

    const onPointerOut = (e: PointerEvent) => {
      if (!activeTargetRef.current) return
      const related = extractTooltipTarget(e.relatedTarget)
      if (related && related === activeTargetRef.current) return
      if (!related) {
        scheduleHide()
      }
    }

    const onFocusIn = (e: FocusEvent) => {
      const target = extractTooltipTarget(e.target)
      if (target) showForElement(target)
    }

    const onFocusOut = () => {
      if (activeTargetRef.current) scheduleHide()
    }

    const onDismiss = () => {
      if (activeTargetRef.current || isVisibleRef.current) hideNow()
    }

    document.addEventListener('pointerover', onPointerOver, true)
    document.addEventListener('pointerout', onPointerOut, true)
    document.addEventListener('focusin', onFocusIn, true)
    document.addEventListener('focusout', onFocusOut, true)
    document.addEventListener('pointerdown', onDismiss, true)
    window.addEventListener('scroll', onDismiss, true)
    window.addEventListener('resize', onDismiss)
    window.addEventListener('blur', onDismiss)

    return () => {
      clearTimers()
      document.removeEventListener('pointerover', onPointerOver, true)
      document.removeEventListener('pointerout', onPointerOut, true)
      document.removeEventListener('focusin', onFocusIn, true)
      document.removeEventListener('focusout', onFocusOut, true)
      document.removeEventListener('pointerdown', onDismiss, true)
      window.removeEventListener('scroll', onDismiss, true)
      window.removeEventListener('resize', onDismiss)
      window.removeEventListener('blur', onDismiss)
    }
  }, [clearTimers, hideNow, scheduleHide, showForElement])

  if (!visible || !active) return null

  const lines = active.text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)

  const isRich =
    Boolean(active.title) || lines.length > 1 || visualTextWidth(active.text) > 28
  const maxViewportWidth = Math.max(160, window.innerWidth - VIEWPORT_PAD * 2)
  const resolvedMaxWidth = Math.min(
    active.maxWidth ?? (isRich ? 316 : 260),
    maxViewportWidth,
  )

  const renderRichLines = () =>
    lines.map((line, idx) => {
      if (line.startsWith('• ') || line.startsWith('- ')) {
        const content = line.slice(2).trim()
        return (
          <div key={idx} className="neko-tooltip-bullet">
            <span className="neko-tooltip-dot" aria-hidden="true" />
            <span>{content}</span>
          </div>
        )
      }
      if (line.startsWith('注：') || line.startsWith('提示：')) {
        return (
          <div key={idx} className="neko-tooltip-note">
            {line}
          </div>
        )
      }
      return (
        <div key={idx} className="neko-tooltip-para">
          {line}
        </div>
      )
    })

  return createPortal(
    <div
      ref={tipRef}
      role="tooltip"
      className={`neko-tooltip is-${layout.placement} ${isRich ? 'is-rich' : 'is-compact'} ${layout.ready ? 'is-ready' : ''}`}
      style={{
        left: layout.left,
        top: layout.top,
        maxWidth: resolvedMaxWidth,
        ['--tip-arrow-x' as string]: `${layout.arrowLeft}px`,
      }}
    >
      <div className="neko-tooltip-inner">
        {active.title && <div className="neko-tooltip-title">{active.title}</div>}
        {isRich ? (
          <div className="neko-tooltip-body">{renderRichLines()}</div>
        ) : (
          <span>{active.text}</span>
        )}
      </div>
    </div>,
    document.body,
  )
}
