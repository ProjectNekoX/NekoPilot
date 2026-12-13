import { useEffect, useState } from 'react'
import {
  ChevronDown,
  ChevronRight,
  GitCommitHorizontal,
  History,
  RefreshCw,
  Sparkles,
  X,
} from 'lucide-react'
import type { AppChangelog, GitDiffResult } from '../types'
import { backend } from '../wailsBridge'
import DiffViewer from './DiffViewer'

interface Props {
  open: boolean
  onClose: () => void
}

export default function ChangelogModal({ open, onClose }: Props) {
  const [tab, setTab] = useState<'releases' | 'commits'>('releases')
  const [data, setData] = useState<AppChangelog | null>(null)
  const [loading, setLoading] = useState(false)
  const [selectedHash, setSelectedHash] = useState<string | null>(null)
  const [commitDiffs, setCommitDiffs] = useState<Record<string, GitDiffResult>>({})
  const [loadingHash, setLoadingHash] = useState<string | null>(null)

  const loadChangelog = () => {
    if (!backend.isAvailable()) return
    setLoading(true)
    backend
      .getAppChangelog(30)
      .then((res) => {
        setData(res)
      })
      .catch(() => {})
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    if (!open) return
    loadChangelog()
  }, [open])

  const toggleCommit = (hash: string) => {
    if (selectedHash === hash) {
      setSelectedHash(null)
      return
    }
    setSelectedHash(hash)
    if (commitDiffs[hash] || !backend.isAvailable()) return
    setLoadingHash(hash)
    backend
      .getCommitDiff(hash)
      .then((res) => {
        setCommitDiffs((prev) => ({ ...prev, [hash]: res }))
      })
      .catch(() => {})
      .finally(() => setLoadingHash(null))
  }

  if (!open) return null

  return (
    <div
      className="fixed z-50 flex items-center justify-center p-4"
      style={{
        top: 0,
        right: 0,
        bottom: 0,
        left: 'var(--rail)',
        margin: 0,
        background: 'rgba(12, 10, 32, 0.56)',
        backdropFilter: 'blur(7px)',
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        className="neko-card flex w-full max-w-3xl flex-col overflow-hidden p-0"
        style={{
          maxHeight: '84vh',
          background: 'var(--surface-strong)',
          borderColor: 'var(--line-strong)',
          boxShadow: 'var(--shadow-lg)',
        }}
      >
        {/* Header */}
        <div
          className="flex flex-wrap items-center justify-between gap-3 px-5 py-4"
          style={{ borderBottom: '1px solid var(--line)' }}
        >
          <div className="flex items-center gap-2.5">
            <div
              className="flex h-9 w-9 items-center justify-center rounded-xl"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
            >
              <History className="h-4.5 w-4.5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h3 className="m-0 text-[15.5px] font-extrabold">
                  更新日志与提交记录
                </h3>
                <span
                  className="mono rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                >
                  v{data?.current_version || '0.9.1'}
                </span>
              </div>
              <div className="text-[11.5px]" style={{ color: 'var(--muted)' }}>
                查看 NekoPilot 版本特性更新及本机 Git 仓库提交改动明细
              </div>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <div className="neko-modes">
              <button
                type="button"
                aria-pressed={tab === 'releases'}
                onClick={() => setTab('releases')}
              >
                <Sparkles className="mr-1 inline h-3 w-3" /> 版本日志
              </button>
              <button
                type="button"
                aria-pressed={tab === 'commits'}
                onClick={() => setTab('commits')}
              >
                <GitCommitHorizontal className="mr-1 inline h-3 w-3" /> 本地提交
                {data?.commits?.length ? ` (${data.commits.length})` : ''}
              </button>
            </div>
            <button
              type="button"
              onClick={loadChangelog}
              disabled={loading}
              className="neko-btn neko-btn-soft p-1.5"
              title="刷新提交记录"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              className="neko-btn neko-btn-soft p-1.5"
              aria-label="关闭"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {tab === 'releases' ? (
            <div className="space-y-3.5">
              {(data?.releases ?? []).map((rel) => (
                <div
                  key={rel.version}
                  className="neko-subbox p-4 space-y-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span
                        className="mono rounded-lg px-2.5 py-0.5 text-xs font-extrabold"
                        style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                      >
                        v{rel.version}
                      </span>
                      <span className="text-[13.5px] font-bold">{rel.title}</span>
                    </div>
                    <span className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                      {rel.date}
                    </span>
                  </div>
                  <ul className="m-0 pl-4 space-y-1.5 text-xs leading-relaxed">
                    {rel.highlights.map((item, i) => (
                      <li key={i} style={{ color: 'var(--ink)' }}>
                        {item}
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          ) : !data?.is_git_repo ? (
            <div
              className="neko-subbox py-10 text-center text-xs"
              style={{ color: 'var(--muted)' }}
            >
              当前安装目录未检测到本地 Git 仓库，仅展示版本更新日志。
            </div>
          ) : (data?.commits ?? []).length === 0 ? (
            <div
              className="neko-subbox py-10 text-center text-xs"
              style={{ color: 'var(--muted)' }}
            >
              {loading ? '正在加载提交历史...' : '暂无本地提交记录'}
            </div>
          ) : (
            <div className="space-y-2">
              {data.commits.map((c) => {
                const expanded = selectedHash === c.hash
                const diffObj = commitDiffs[c.hash]
                return (
                  <div
                    key={c.hash}
                    className="overflow-hidden rounded-xl"
                    style={{
                      border: '1px solid var(--line)',
                      background: 'var(--surface-soft)',
                    }}
                  >
                    <button
                      type="button"
                      onClick={() => toggleCommit(c.hash)}
                      className="flex w-full items-start justify-between gap-3 px-3.5 py-2.5 text-left text-xs transition hover:opacity-90"
                    >
                      <div className="flex items-start gap-2 min-w-0">
                        {expanded ? (
                          <ChevronDown className="mt-0.5 h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                        ) : (
                          <ChevronRight className="mt-0.5 h-3.5 w-3.5 shrink-0" style={{ color: 'var(--muted)' }} />
                        )}
                        <div className="min-w-0 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <code
                              className="mono rounded px-1.5 py-0.5 text-[10.5px] font-bold"
                              style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                            >
                              {c.short_hash}
                            </code>
                            <span className="font-semibold break-words">{c.subject}</span>
                          </div>
                          {c.stat && (
                            <div className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
                              {c.stat}
                            </div>
                          )}
                        </div>
                      </div>
                      <div className="shrink-0 text-right">
                        <div className="mono text-[11px]" style={{ color: 'var(--muted)' }}>
                          {c.date}
                        </div>
                        <div className="text-[10.5px]" style={{ color: 'var(--muted)' }}>
                          {c.author}
                        </div>
                      </div>
                    </button>
                    {expanded && (
                      <div
                        className="p-3"
                        style={{ borderTop: '1px solid var(--line)' }}
                      >
                        {loadingHash === c.hash ? (
                          <div className="py-6 text-center text-xs" style={{ color: 'var(--muted)' }}>
                            正在解析提交改动 Diff...
                          </div>
                        ) : (
                          <DiffViewer
                            lines={diffObj?.lines ?? []}
                            truncated={diffObj?.truncated}
                            note={diffObj?.note}
                            maxHeightClass="max-h-[38vh]"
                          />
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
