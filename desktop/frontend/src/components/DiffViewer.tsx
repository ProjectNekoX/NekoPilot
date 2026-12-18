import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Filter, Image as ImageIcon, Maximize2, X } from 'lucide-react'
import type { DiffLine, ImageDiffItem } from '../types'

const DIFF_CHANGES_ONLY_KEY = 'nekopilot_diff_changes_only'
const INITIAL_RENDER_LINES = 250
const CHUNK_RENDER_LINES = 350

interface Props {
  lines: DiffLine[]
  images?: ImageDiffItem[]
  truncated?: boolean
  note?: string
  emptyText?: string
  maxHeightClass?: string
  fillHeight?: boolean
}

interface LightboxState {
  title: string
  subtitle: string
  src: string
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function formatDims(w?: number, h?: number): string {
  if (!w || !h) return ''
  return `${w} × ${h} px`
}

function statusMeta(status: string): { label: string; bg: string; color: string } {
  switch (status) {
    case 'A':
      return { label: '新增图片', bg: 'var(--good-soft)', color: 'var(--good)' }
    case 'D':
      return { label: '删除图片', bg: 'var(--bad-soft)', color: 'var(--bad)' }
    default:
      return { label: '修改图片', bg: 'var(--accent-soft)', color: 'var(--accent)' }
  }
}

export default function DiffViewer({
  lines,
  images = [],
  truncated = false,
  note = '',
  emptyText = '暂无差异内容',
  maxHeightClass = 'max-h-[48vh]',
  fillHeight = false,
}: Props) {
  const [lightbox, setLightbox] = useState<LightboxState | null>(null)
  const [renderLimit, setRenderLimit] = useState<number>(INITIAL_RENDER_LINES)
  const scrollBoxRef = useRef<HTMLDivElement | null>(null)
  const sentinelRef = useRef<HTMLDivElement | null>(null)
  const [changesOnly, setChangesOnly] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(DIFF_CHANGES_ONLY_KEY) === '1'
    } catch {
      return false
    }
  })

  const toggleChangesOnly = () => {
    setChangesOnly((prev) => {
      const next = !prev
      try {
        window.localStorage.setItem(DIFF_CHANGES_ONLY_KEY, next ? '1' : '0')
      } catch {
        // ignore storage errors
      }
      return next
    })
  }

  useEffect(() => {
    if (!lightbox) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setLightbox(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [lightbox])

  const diffStats = useMemo(() => {
    let adds = 0
    let dels = 0
    let ctx = 0
    for (const l of lines || []) {
      if (l.type === 'add') adds++
      else if (l.type === 'del') dels++
      else if (l.type === 'ctx') ctx++
    }
    return { adds, dels, ctx }
  }, [lines])

  const visibleLines = useMemo(() => {
    if (!Array.isArray(lines) || lines.length === 0) return []
    if (!changesOnly) return lines

    // Filter out unchanged context ('ctx') lines while preserving file headers ('meta')
    // and hunk headers ('hunk') that actually contain added/deleted lines.
    const out: DiffLine[] = []
    let pendingMeta: DiffLine[] = []
    let pendingHunk: DiffLine | null = null

    for (const l of lines) {
      if (l.type === 'meta') {
        if (l.text.startsWith('diff --git ')) {
          pendingMeta = [l]
          pendingHunk = null
        } else {
          pendingMeta.push(l)
        }
        continue
      }
      if (l.type === 'hunk') {
        pendingHunk = l
        continue
      }
      if (l.type === 'add' || l.type === 'del') {
        if (pendingMeta.length > 0) {
          out.push(...pendingMeta)
          pendingMeta = []
        }
        if (pendingHunk !== null) {
          out.push(pendingHunk)
          pendingHunk = null
        }
        out.push(l)
      }
    }
    return out
  }, [lines, changesOnly])

  // Reset progressive render window whenever diff source or filter mode changes
  useEffect(() => {
    setRenderLimit(INITIAL_RENDER_LINES)
  }, [lines, changesOnly])

  const renderedLines = useMemo(
    () => (visibleLines.length > renderLimit ? visibleLines.slice(0, renderLimit) : visibleLines),
    [visibleLines, renderLimit],
  )
  const remainingLineCount = Math.max(0, visibleLines.length - renderedLines.length)

  // Auto-load next chunk of diff rows when scrolling near bottom of scroll container
  useEffect(() => {
    if (remainingLineCount <= 0) return
    const sentinel = sentinelRef.current
    const root = scrollBoxRef.current
    if (!sentinel || !root || typeof IntersectionObserver === 'undefined') return
    const obs = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setRenderLimit((prev) => prev + CHUNK_RENDER_LINES)
        }
      },
      { root, rootMargin: '220px 0px' },
    )
    obs.observe(sentinel)
    return () => obs.disconnect()
  }, [remainingLineCount, renderedLines.length])

  const hasImages = Array.isArray(images) && images.length > 0
  // Hide redundant "Binary files a/... and b/... differ" meta-only lines when image preview is rendered
  const hasMeaningfulTextLines =
    Array.isArray(lines) &&
    lines.length > 0 &&
    (!hasImages ||
      lines.some((l) => l.type !== 'meta'))

  if (!hasImages && (!lines || lines.length === 0)) {
    return (
      <div
        className={`neko-subbox px-4 text-center text-xs ${
          fillHeight ? 'flex flex-1 items-center justify-center py-10' : 'py-8'
        }`}
        style={{ color: 'var(--muted)' }}
      >
        {note || emptyText}
      </div>
    )
  }

  return (
    <div className={fillHeight ? 'flex min-h-0 flex-1 flex-col gap-3' : 'space-y-3'}>
      {/* Visual Image Diff Preview */}
      {hasImages && (
        <div
          className={
            fillHeight
              ? hasMeaningfulTextLines
                ? 'max-h-[45%] shrink-0 space-y-2.5 overflow-y-auto pr-0.5'
                : 'min-h-0 flex-1 space-y-2.5 overflow-y-auto pr-0.5'
              : 'space-y-2.5'
          }
        >
          {images.map((img, idx) => {
            const st = statusMeta(img.status)
            const deltaBytes = (img.after_size || 0) - (img.before_size || 0)
            const hasBefore = Boolean(img.before_data_url)
            const hasAfter = Boolean(img.after_data_url)
            const showSideBySide = hasBefore && hasAfter

            return (
              <div
                key={`${img.path}-${idx}`}
                className="overflow-hidden rounded-xl"
                style={{
                  border: '1px solid var(--line)',
                  background: 'var(--surface-soft)',
                }}
              >
                <div
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[11px]"
                  style={{
                    borderBottom: '1px solid var(--line)',
                    background: 'var(--surface-strong)',
                  }}
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <ImageIcon className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                    <span
                      className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-bold"
                      style={{ background: st.bg, color: st.color }}
                    >
                      {st.label}
                    </span>
                    <code className="mono truncate font-bold text-[11.5px] select-text">
                      {img.path}
                    </code>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 shrink-0 text-[10.5px]" style={{ color: 'var(--muted)' }}>
                    <span className="mono uppercase">{img.mime.replace('image/', '')}</span>
                    {hasBefore && hasAfter ? (
                      <span className="mono">
                        {formatBytes(img.before_size)} → {formatBytes(img.after_size)}
                        {deltaBytes !== 0 && (
                          <span
                            className="ml-1 font-bold"
                            style={{ color: deltaBytes > 0 ? 'var(--warn)' : 'var(--good)' }}
                          >
                            ({deltaBytes > 0 ? '+' : ''}
                            {formatBytes(Math.abs(deltaBytes))})
                          </span>
                        )}
                      </span>
                    ) : (
                      <span className="mono">
                        {formatBytes(hasAfter ? img.after_size : img.before_size)}
                      </span>
                    )}
                  </div>
                </div>

                {img.note && !hasBefore && !hasAfter ? (
                  <div className="px-4 py-6 text-center text-xs" style={{ color: 'var(--muted)' }}>
                    {img.note}
                  </div>
                ) : (
                  <div
                    className={`grid gap-3 p-3 ${
                      showSideBySide ? 'grid-cols-1 md:grid-cols-2' : 'grid-cols-1'
                    }`}
                  >
                    {hasBefore && (
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                          <span
                            className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-bold"
                            style={{ background: 'var(--bad-soft)', color: 'var(--bad)' }}
                          >
                            修改前 (HEAD)
                          </span>
                          <span className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
                            {[formatDims(img.before_width, img.before_height), formatBytes(img.before_size)]
                              .filter(Boolean)
                              .join(' · ')}
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setLightbox({
                              title: `${img.path} · 修改前`,
                              subtitle: [
                                formatDims(img.before_width, img.before_height),
                                formatBytes(img.before_size),
                              ]
                                .filter(Boolean)
                                .join(' · '),
                              src: img.before_data_url!,
                            })
                          }
                          data-tooltip="点击放大查看修改前原图"
                          className="neko-checkerboard group relative flex h-56 w-full items-center justify-center overflow-hidden rounded-xl p-3 transition hover:brightness-[1.02]"
                          style={{
                            border: '1px solid rgba(220, 53, 69, 0.28)',
                            cursor: 'zoom-in',
                          }}
                        >
                          <img
                            src={img.before_data_url}
                            alt={`${img.path} before`}
                            className="max-h-full max-w-full object-contain drop-shadow-sm"
                          />
                          <span className="pointer-events-none absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[10px] font-bold opacity-0 transition group-hover:opacity-100"
                            style={{
                              background: 'var(--surface-strong)',
                              color: 'var(--ink)',
                              border: '1px solid var(--line)',
                            }}
                          >
                            <Maximize2 className="h-3 w-3" /> 放大
                          </span>
                        </button>
                      </div>
                    )}

                    {hasAfter && (
                      <div className="space-y-1.5">
                        <div className="flex items-center justify-between gap-2 text-[11px]">
                          <span
                            className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-bold"
                            style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                          >
                            {hasBefore ? '修改后 (工作区)' : '当前图片'}
                          </span>
                          <span className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
                            {[formatDims(img.after_width, img.after_height), formatBytes(img.after_size)]
                              .filter(Boolean)
                              .join(' · ')}
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setLightbox({
                              title: `${img.path} · ${hasBefore ? '修改后' : '当前图片'}`,
                              subtitle: [
                                formatDims(img.after_width, img.after_height),
                                formatBytes(img.after_size),
                              ]
                                .filter(Boolean)
                                .join(' · '),
                              src: img.after_data_url!,
                            })
                          }
                          data-tooltip="点击放大查看修改后原图"
                          className="neko-checkerboard group relative flex h-56 w-full items-center justify-center overflow-hidden rounded-xl p-3 transition hover:brightness-[1.02]"
                          style={{
                            border: '1px solid rgba(14, 165, 122, 0.3)',
                            cursor: 'zoom-in',
                          }}
                        >
                          <img
                            src={img.after_data_url}
                            alt={`${img.path} after`}
                            className="max-h-full max-w-full object-contain drop-shadow-sm"
                          />
                          <span
                            className="pointer-events-none absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[10px] font-bold opacity-0 transition group-hover:opacity-100"
                            style={{
                              background: 'var(--surface-strong)',
                              color: 'var(--ink)',
                              border: '1px solid var(--line)',
                            }}
                          >
                            <Maximize2 className="h-3 w-3" /> 放大
                          </span>
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {/* Structured Text Diff Table */}
      {hasMeaningfulTextLines && (
        <div
          className={`overflow-hidden rounded-xl ${fillHeight ? 'flex min-h-0 flex-1 flex-col' : ''}`}
          style={{
            border: '1px solid var(--line)',
            background: 'var(--surface-soft)',
          }}
        >
          {/* Diff Toolbar: stats + changes-only toggle */}
          <div
            className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 text-[11px]"
            style={{
              borderBottom: '1px solid var(--line)',
              background: 'var(--surface-strong)',
            }}
          >
            <div className="flex flex-wrap items-center gap-2 min-w-0">
              {(diffStats.adds > 0 || diffStats.dels > 0) && (
                <span className="mono font-bold shrink-0">
                  <span style={{ color: 'var(--good)' }}>+{diffStats.adds}</span>{' '}
                  <span style={{ color: 'var(--bad)' }}>-{diffStats.dels}</span>
                </span>
              )}
              {changesOnly && diffStats.ctx > 0 && (
                <span className="text-[10.5px] shrink-0" style={{ color: 'var(--muted)' }}>
                  · 已隐藏 {diffStats.ctx} 行未改动内容
                </span>
              )}
              {note && (
                <span className="truncate text-[10.5px]" style={{ color: 'var(--muted)' }}>
                  {diffStats.adds > 0 || diffStats.dels > 0 ? '· ' : ''}
                  {note}
                </span>
              )}
            </div>
            <button
              type="button"
              onClick={toggleChangesOnly}
              aria-pressed={changesOnly}
              data-tooltip={
                changesOnly
                  ? '当前仅显示新增 (+) 与删除 (-) 行，点击恢复显示完整上下文'
                  : '点击隐藏未改动的上下文行，只显示新增与删除行'
              }
              className="inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-bold transition"
              style={{
                background: changesOnly ? 'var(--accent)' : 'var(--surface-soft)',
                color: changesOnly ? '#ffffff' : 'var(--muted)',
                border: changesOnly ? '1px solid transparent' : '1px solid var(--line)',
                cursor: 'pointer',
              }}
            >
              <Filter className="h-3 w-3" />
              <span>只显示修改/删除行</span>
            </button>
          </div>
          <div
            ref={scrollBoxRef}
            className={`${fillHeight ? 'min-h-0 flex-1' : maxHeightClass} overflow-auto mono text-[11.5px] leading-[1.55]`}
          >
            {visibleLines.length === 0 ? (
              <div className="px-4 py-8 text-center text-xs" style={{ color: 'var(--muted)' }}>
                {changesOnly
                  ? '当前视图无新增或删除行（可关闭右上角「只显示修改/删除行」查看上下文）'
                  : emptyText}
              </div>
            ) : (
            <table className="w-full border-collapse">
              <tbody>
                {renderedLines.map((line, idx) => {
                  if (line.type === 'meta') {
                    return (
                      <tr
                        key={idx}
                        style={{
                          background: 'var(--surface-strong)',
                          borderTop: idx > 0 ? '1px solid var(--line)' : undefined,
                          borderBottom: '1px solid var(--line)',
                        }}
                      >
                        <td
                          colSpan={3}
                          className="px-3 py-1.5 text-[11px] font-bold select-text"
                          style={{ color: 'var(--accent)' }}
                        >
                          {line.text}
                        </td>
                      </tr>
                    )
                  }
                  if (line.type === 'hunk') {
                    return (
                      <tr
                        key={idx}
                        style={{
                          background: 'var(--accent-soft)',
                          color: 'var(--accent)',
                        }}
                      >
                        <td colSpan={3} className="px-3 py-1 text-[11px] font-semibold">
                          {line.text}
                        </td>
                      </tr>
                    )
                  }

                  const isAdd = line.type === 'add'
                  const isDel = line.type === 'del'
                  const rowBg = isAdd
                    ? 'rgba(16, 185, 129, 0.13)'
                    : isDel
                      ? 'rgba(239, 68, 68, 0.13)'
                      : 'transparent'
                  const marker = isAdd ? '+' : isDel ? '-' : ' '
                  const markerColor = isAdd
                    ? 'var(--good)'
                    : isDel
                      ? 'var(--bad)'
                      : 'var(--muted)'

                  return (
                    <tr key={idx} style={{ background: rowBg }}>
                      <td
                        className="w-10 select-none px-2 py-0.5 text-right text-[10.5px] align-top"
                        style={{
                          color: 'var(--muted)',
                          borderRight: '1px solid var(--line)',
                          opacity: 0.72,
                        }}
                      >
                        {line.old_line ?? ''}
                      </td>
                      <td
                        className="w-10 select-none px-2 py-0.5 text-right text-[10.5px] align-top"
                        style={{
                          color: 'var(--muted)',
                          borderRight: '1px solid var(--line)',
                          opacity: 0.72,
                        }}
                      >
                        {line.new_line ?? ''}
                      </td>
                      <td className="px-2.5 py-0.5 whitespace-pre-wrap break-all select-text">
                        <span
                          className="mr-1.5 inline-block w-2.5 select-none font-bold"
                          style={{ color: markerColor }}
                        >
                          {marker}
                        </span>
                        <span style={{ color: 'var(--ink)' }}>{line.text}</span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            )}
            {remainingLineCount > 0 && (
              <div
                ref={sentinelRef}
                className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[11px]"
                style={{
                  borderTop: '1px dashed var(--line)',
                  background: 'var(--surface-strong)',
                  color: 'var(--muted)',
                }}
              >
                <span>
                  已懒加载渲染 {renderedLines.length} / {visibleLines.length} 行（向下滚动自动加载）
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setRenderLimit((prev) => prev + CHUNK_RENDER_LINES)}
                    className="neko-btn neko-btn-soft py-0.5 px-2 text-[10.5px]"
                  >
                    再加载 {Math.min(CHUNK_RENDER_LINES, remainingLineCount)} 行
                  </button>
                  <button
                    type="button"
                    onClick={() => setRenderLimit(visibleLines.length)}
                    className="neko-btn neko-btn-soft py-0.5 px-2 text-[10.5px]"
                  >
                    展开全部剩余 {remainingLineCount} 行
                  </button>
                </div>
              </div>
            )}
          </div>
          {truncated && (
            <div
              className="px-3 py-1.5 text-[11px] font-medium"
              style={{
                borderTop: '1px solid var(--line)',
                background: 'var(--warn-soft)',
                color: 'var(--warn)',
              }}
            >
              差异内容较长，已截断显示前 {lines.length} 行
            </div>
          )}
        </div>
      )}

      {/* Lightbox Zoom Modal */}
      {lightbox &&
        createPortal(
          <div
            className="fixed inset-0 z-[160] flex items-center justify-center p-6"
            style={{
              background: 'rgba(18, 10, 28, 0.72)',
              backdropFilter: 'blur(8px)',
            }}
            onClick={() => setLightbox(null)}
          >
            <div
              className="neko-card flex max-h-[88vh] max-w-[88vw] flex-col gap-3 p-4"
              style={{
                background: 'var(--surface-strong)',
                borderColor: 'var(--line-strong)',
                boxShadow: 'var(--shadow-lg)',
              }}
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-center justify-between gap-4">
                <div className="min-w-0">
                  <div className="mono truncate text-xs font-bold">{lightbox.title}</div>
                  {lightbox.subtitle && (
                    <div className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                      {lightbox.subtitle}
                    </div>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => setLightbox(null)}
                  className="neko-btn neko-btn-soft p-1.5"
                  aria-label="关闭预览"
                  data-tooltip="关闭预览 (Esc)"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
              <div
                className="neko-checkerboard flex min-h-[240px] min-w-[320px] flex-1 items-center justify-center overflow-auto rounded-xl p-4"
                style={{ border: '1px solid var(--line)' }}
              >
                <img
                  src={lightbox.src}
                  alt={lightbox.title}
                  className="max-h-[72vh] max-w-[80vw] object-contain"
                />
              </div>
            </div>
          </div>,
          document.body,
        )}
    </div>
  )
}
