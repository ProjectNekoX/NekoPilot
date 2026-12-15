import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CSSProperties, KeyboardEvent, ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Check, ChevronDown } from 'lucide-react'

export interface NekoSelectOption<T extends string | number = string> {
  value: T
  label: string
  badge?: string
  description?: string
  disabled?: boolean
}

interface NekoSelectProps<T extends string | number = string> {
  value: T
  options: NekoSelectOption<T>[]
  onChange: (value: T) => void
  icon?: ReactNode
  placeholder?: string
  title?: string
  ariaLabel?: string
  className?: string
  menuClassName?: string
  style?: CSSProperties
  disabled?: boolean
  size?: 'sm' | 'md'
}

interface MenuPosition {
  top?: number
  bottom?: number
  left: number
  minWidth: number
  maxWidth: number
  maxHeight: number
  placement: 'bottom' | 'top'
}

export default function NekoSelect<T extends string | number = string>({
  value,
  options,
  onChange,
  icon,
  placeholder = '请选择...',
  title,
  ariaLabel,
  className = '',
  menuClassName = '',
  style,
  disabled = false,
  size = 'md',
}: NekoSelectProps<T>) {
  const [open, setOpen] = useState(false)
  const [highlightIdx, setHighlightIdx] = useState(-1)
  const [menuPos, setMenuPos] = useState<MenuPosition | null>(null)

  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const menuRef = useRef<HTMLDivElement | null>(null)
  const optionsRef = useRef(options)
  optionsRef.current = options
  const shouldScrollHighlightRef = useRef(false)

  const selectedIndex = useMemo(
    () => options.findIndex((o) => o.value === value),
    [options, value],
  )
  const selectedIndexRef = useRef(selectedIndex)
  selectedIndexRef.current = selectedIndex
  const selectedOption = selectedIndex >= 0 ? options[selectedIndex] : undefined

  const computePosition = useCallback(() => {
    const el = triggerRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    const viewportW = window.innerWidth
    const viewportH = window.innerHeight
    const gap = 6
    const padding = 10
    const opts = optionsRef.current

    const estimatedItemH = opts.some((o) => o.description) ? 46 : 34
    const estimatedH = Math.min(280, opts.length * estimatedItemH + 12)

    const spaceBelow = viewportH - rect.bottom - padding
    const spaceAbove = rect.top - padding
    const openUpward = spaceBelow < Math.min(estimatedH, 180) && spaceAbove > spaceBelow

    const minWidth = Math.max(rect.width, 150)
    const maxWidth = Math.max(minWidth, Math.min(420, viewportW - padding * 2))
    let left = rect.left
    if (left + minWidth > viewportW - padding) {
      left = Math.max(padding, viewportW - padding - minWidth)
    }

    if (openUpward) {
      setMenuPos({
        bottom: viewportH - rect.top + gap,
        left,
        minWidth,
        maxWidth,
        maxHeight: Math.max(120, Math.min(300, spaceAbove - gap)),
        placement: 'top',
      })
    } else {
      setMenuPos({
        top: rect.bottom + gap,
        left,
        minWidth,
        maxWidth,
        maxHeight: Math.max(120, Math.min(300, spaceBelow - gap)),
        placement: 'bottom',
      })
    }
  }, [])

  useLayoutEffect(() => {
    if (!open) return
    computePosition()
  }, [open, computePosition])

  // Initialize highlight & scroll selected item into view ONLY when opening,
  // never on unrelated parent re-renders or inline options array updates.
  useEffect(() => {
    if (!open) return
    shouldScrollHighlightRef.current = true
    setHighlightIdx(selectedIndexRef.current >= 0 ? selectedIndexRef.current : 0)
  }, [open])

  useEffect(() => {
    if (!open) return

    const handleOutsideMouseDown = (e: MouseEvent) => {
      const target = e.target as Node | null
      if (!target) return
      if (triggerRef.current?.contains(target)) return
      if (menuRef.current?.contains(target)) return
      setOpen(false)
    }

    const handleScrollOrResize = (e: Event) => {
      const target = e.target as Node | null
      if (target && (target === menuRef.current || menuRef.current?.contains(target))) return
      computePosition()
    }

    const handleWindowBlur = () => setOpen(false)

    document.addEventListener('mousedown', handleOutsideMouseDown, true)
    window.addEventListener('resize', handleScrollOrResize)
    window.addEventListener('scroll', handleScrollOrResize, true)
    window.addEventListener('blur', handleWindowBlur)

    return () => {
      document.removeEventListener('mousedown', handleOutsideMouseDown, true)
      window.removeEventListener('resize', handleScrollOrResize)
      window.removeEventListener('scroll', handleScrollOrResize, true)
      window.removeEventListener('blur', handleWindowBlur)
    }
  }, [open, computePosition])

  // Scroll strictly within menuRef (never scrollIntoView on outer page) and ONLY on initial open / keyboard nav.
  useEffect(() => {
    if (!open || !menuPos || highlightIdx < 0 || !shouldScrollHighlightRef.current) return
    shouldScrollHighlightRef.current = false
    const menu = menuRef.current
    if (!menu) return
    const itemEl = menu.querySelector<HTMLElement>(`[data-option-idx="${highlightIdx}"]`)
    if (!itemEl) return
    const itemTop = itemEl.offsetTop
    const itemBottom = itemTop + itemEl.offsetHeight
    const viewTop = menu.scrollTop
    const viewBottom = viewTop + menu.clientHeight
    if (itemTop < viewTop) {
      menu.scrollTop = Math.max(0, itemTop - 5)
    } else if (itemBottom > viewBottom) {
      menu.scrollTop = itemBottom - menu.clientHeight + 5
    }
  }, [open, menuPos, highlightIdx])

  const selectAt = (idx: number) => {
    const opt = options[idx]
    if (!opt || opt.disabled) return
    onChange(opt.value)
    setOpen(false)
    triggerRef.current?.focus()
  }

  const moveHighlight = (delta: number) => {
    if (options.length === 0) return
    let next = highlightIdx
    for (let step = 0; step < options.length; step++) {
      next = (next + delta + options.length) % options.length
      if (!options[next].disabled) {
        shouldScrollHighlightRef.current = true
        setHighlightIdx(next)
        return
      }
    }
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return
    if (e.key === 'Escape') {
      if (open) {
        e.preventDefault()
        setOpen(false)
      }
      return
    }
    if (e.key === 'Tab') {
      if (open) setOpen(false)
      return
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      if (!open) {
        setOpen(true)
      } else {
        moveHighlight(1)
      }
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      if (!open) {
        setOpen(true)
      } else {
        moveHighlight(-1)
      }
      return
    }
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault()
      if (!open) {
        setOpen(true)
      } else if (highlightIdx >= 0) {
        selectAt(highlightIdx)
      }
    }
  }

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        role="combobox"
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-label={ariaLabel}
        disabled={disabled}
        data-tooltip={title}
        style={style}
        onClick={() => !disabled && setOpen((v) => !v)}
        onKeyDown={handleKeyDown}
        className={`neko-select-trigger ${size === 'sm' ? 'is-sm' : ''} ${open ? 'is-open' : ''} ${className}`}
      >
        {icon && <span className="neko-select-icon">{icon}</span>}
        <span className="neko-select-value">
          {selectedOption ? (
            <>
              <span className="truncate">{selectedOption.label}</span>
              {selectedOption.badge && (
                <span className="neko-select-badge">{selectedOption.badge}</span>
              )}
            </>
          ) : (
            <span className="truncate opacity-60">{placeholder}</span>
          )}
        </span>
        <ChevronDown className={`neko-select-caret ${open ? 'is-open' : ''}`} />
      </button>

      {open &&
        menuPos &&
        createPortal(
          <div
            ref={menuRef}
            role="listbox"
            className={`neko-select-menu ${menuPos.placement === 'top' ? 'is-top' : 'is-bottom'} ${menuClassName}`}
            style={{
              top: menuPos.top,
              bottom: menuPos.bottom,
              left: menuPos.left,
              minWidth: menuPos.minWidth,
              maxWidth: menuPos.maxWidth,
              maxHeight: menuPos.maxHeight,
            }}
          >
            {options.map((opt, idx) => {
              const isSelected = opt.value === value
              const isHighlighted = idx === highlightIdx
              return (
                <button
                  key={String(opt.value)}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  disabled={opt.disabled}
                  data-option-idx={idx}
                  onMouseMove={() => {
                    if (!opt.disabled && highlightIdx !== idx) {
                      setHighlightIdx(idx)
                    }
                  }}
                  onMouseDown={(e) => {
                    e.preventDefault()
                    selectAt(idx)
                  }}
                  className={`neko-select-option ${isSelected ? 'is-selected' : ''} ${
                    isHighlighted ? 'is-highlighted' : ''
                  }`}
                >
                  <div className="min-w-0 flex-1 text-left">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate">{opt.label}</span>
                      {opt.badge && (
                        <span
                          className={`neko-select-badge ${isSelected ? 'is-selected' : ''}`}
                        >
                          {opt.badge}
                        </span>
                      )}
                    </div>
                    {opt.description && (
                      <div className="neko-select-option-desc">{opt.description}</div>
                    )}
                  </div>
                  <span className="neko-select-check" aria-hidden="true">
                    {isSelected && <Check className="h-3.5 w-3.5" />}
                  </span>
                </button>
              )
            })}
          </div>,
          document.body,
        )}
    </>
  )
}
