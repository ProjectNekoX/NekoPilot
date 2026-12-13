import type { DiffLine } from '../types'

interface Props {
  lines: DiffLine[]
  truncated?: boolean
  note?: string
  emptyText?: string
  maxHeightClass?: string
}

export default function DiffViewer({
  lines,
  truncated = false,
  note = '',
  emptyText = '暂无差异内容',
  maxHeightClass = 'max-h-[48vh]',
}: Props) {
  if (!lines || lines.length === 0) {
    return (
      <div
        className="neko-subbox px-4 py-8 text-center text-xs"
        style={{ color: 'var(--muted)' }}
      >
        {note || emptyText}
      </div>
    )
  }

  return (
    <div
      className="overflow-hidden rounded-xl"
      style={{
        border: '1px solid var(--line)',
        background: 'var(--surface-soft)',
      }}
    >
      {note && (
        <div
          className="px-3 py-1.5 text-[11px]"
          style={{
            borderBottom: '1px solid var(--line)',
            color: 'var(--muted)',
          }}
        >
          {note}
        </div>
      )}
      <div className={`${maxHeightClass} overflow-auto mono text-[11.5px] leading-[1.55]`}>
        <table className="w-full border-collapse">
          <tbody>
            {lines.map((line, idx) => {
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
                    <span style={{ color: isAdd || isDel ? 'var(--ink)' : 'var(--ink)' }}>
                      {line.text}
                    </span>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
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
  )
}
