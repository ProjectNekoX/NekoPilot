import { useEffect, useMemo, useRef, useState, type MutableRefObject } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileDiff,
  FolderOpen,
  GitBranch,
  GitCommitHorizontal,
  Image as ImageIcon,
  Loader2,
  Search,
  Sparkles,
} from 'lucide-react'
import type {
  AppConfig,
  GitCommitFileItem,
  GitCommitFilesResult,
  GitCommitSummary,
  GitDiffResult,
  GitRepoChanges,
} from '../../types'
import { backend } from '../../wailsBridge'
import DiffViewer from '../DiffViewer'
import NekoSelect from '../NekoSelect'
import { DiffSkeleton, gitStatusBadge, PanelLoadingOverlay } from './auditHelpers'

interface Props {
  config: AppConfig | null
  repoRoot: string
  onNotify: (type: 'ok' | 'err', text: string) => void
  refreshRef: MutableRefObject<(() => Promise<void>) | null>
}

export default function GitChangesTab({ config, repoRoot, onNotify, refreshRef }: Props) {
  const [gitDir, setGitDir] = useState(repoRoot)
  const [gitView, setGitView] = useState<'working' | 'commits'>('working')
  const [gitStatus, setGitStatus] = useState<GitRepoChanges | null>(null)
  const [loadingGit, setLoadingGit] = useState(false)
  const [selectedGitFile, setSelectedGitFile] = useState<string | null>(null)
  const [gitFileDiff, setGitFileDiff] = useState<GitDiffResult | null>(null)
  const [loadingGitDiff, setLoadingGitDiff] = useState(false)
  const [gitCommits, setGitCommits] = useState<GitCommitSummary[]>([])
  const [selectedCommitHash, setSelectedCommitHash] = useState<string | null>(null)
  const [commitFilesResult, setCommitFilesResult] = useState<GitCommitFilesResult | null>(null)
  const [loadingCommitFiles, setLoadingCommitFiles] = useState(false)
  const [commitFileSearch, setCommitFileSearch] = useState('')
  const [visibleCommitFileLimit, setVisibleCommitFileLimit] = useState(40)
  const [expandedCommitFiles, setExpandedCommitFiles] = useState<Record<string, boolean>>({})
  const [commitFileDiffs, setCommitFileDiffs] = useState<Record<string, GitDiffResult>>({})
  const [loadingCommitFileMap, setLoadingCommitFileMap] = useState<Record<string, boolean>>({})
  const commitFilesCacheRef = useRef<Map<string, GitCommitFilesResult>>(new Map())
  const commitFileDiffCacheRef = useRef<Map<string, GitDiffResult>>(new Map())

  useEffect(() => {
    if (repoRoot) setGitDir((prev) => prev || repoRoot)
  }, [repoRoot])

  const gitDirPresets = useMemo(() => {
    const list: { label: string; path: string }[] = []
    if (repoRoot) list.push({ label: 'NekoPilot 项目目录', path: repoRoot })
    const roots = config?.modules?.filesystem?.allowed_roots ?? {}
    for (const [alias, rootPath] of Object.entries(roots)) {
      if (rootPath && !list.some((x) => x.path === rootPath)) {
        list.push({ label: `工作区: ${alias}`, path: rootPath })
      }
    }
    return list
  }, [repoRoot, config])

  const fetchGitWorkingDiff = async (dir: string, filePath: string, withMinAnim = false) => {
    if (!backend.isAvailable() || !filePath) return
    setLoadingGitDiff(true)
    const startedAt = performance.now()
    try {
      const diff = await backend.getWorkspaceGitFileDiff(dir, filePath)
      if (withMinAnim) {
        const elapsed = performance.now() - startedAt
        if (elapsed < 220) await new Promise((r) => window.setTimeout(r, 220 - elapsed))
      }
      setGitFileDiff(diff)
    } catch {} finally {
      setLoadingGitDiff(false)
    }
  }

  const fetchSingleCommitFileDiff = async (
    dir: string,
    hash: string,
    file: GitCommitFileItem,
    force = false,
  ) => {
    if (!backend.isAvailable() || !hash || !file.path) return
    const cacheKey = `${dir}::${hash}::${file.path}`
    const cached = commitFileDiffCacheRef.current.get(cacheKey)
    if (cached && !force) {
      setCommitFileDiffs((prev) => (prev[cacheKey] ? prev : { ...prev, [cacheKey]: cached }))
      return
    }
    setLoadingCommitFileMap((prev) => ({ ...prev, [cacheKey]: true }))
    try {
      const diff = await backend.getWorkspaceGitCommitFileDiff(dir, hash, file.path, file.old_path || '')
      commitFileDiffCacheRef.current.set(cacheKey, diff)
      setCommitFileDiffs((prev) => ({ ...prev, [cacheKey]: diff }))
    } catch (e) {
      const errRes: GitDiffResult = {
        repo_dir: dir,
        target: file.path,
        lines: [],
        truncated: false,
        note: `加载该文件差异失败: ${String(e)}`,
      }
      setCommitFileDiffs((prev) => ({ ...prev, [cacheKey]: errRes }))
    } finally {
      setLoadingCommitFileMap((prev) => {
        const next = { ...prev }
        delete next[cacheKey]
        return next
      })
    }
  }

  const toggleCommitFileExpand = (dir: string, hash: string, file: GitCommitFileItem) => {
    const fileKey = `${hash}::${file.path}`
    const willExpand = !expandedCommitFiles[fileKey]
    setExpandedCommitFiles((prev) => ({ ...prev, [fileKey]: willExpand }))
    if (willExpand) void fetchSingleCommitFileDiff(dir, hash, file, false)
  }

  const fetchGitCommitFiles = async (dir: string, hash: string, force = false) => {
    if (!backend.isAvailable() || !hash) return
    const cacheKey = `${dir}::${hash}`
    const cached = commitFilesCacheRef.current.get(cacheKey)
    setCommitFileSearch('')
    setVisibleCommitFileLimit(40)

    const applyResult = (res: GitCommitFilesResult) => {
      setCommitFilesResult(res)
      const firstFile = res.files?.[0]
      if (firstFile) {
        const firstKey = `${hash}::${firstFile.path}`
        setExpandedCommitFiles({ [firstKey]: true })
        void fetchSingleCommitFileDiff(res.repo_dir || dir, hash, firstFile, force)
      } else {
        setExpandedCommitFiles({})
      }
    }

    if (cached && !force) {
      applyResult(cached)
      setLoadingCommitFiles(false)
      return
    }
    setLoadingCommitFiles(true)
    try {
      const res = await backend.getWorkspaceGitCommitFiles(dir, hash)
      commitFilesCacheRef.current.set(cacheKey, res)
      applyResult(res)
    } catch (e) {
      if (!cached) {
        setCommitFilesResult({
          repo_dir: dir,
          hash,
          files: [],
          error: `读取提交文件列表失败: ${String(e)}`,
        })
        setExpandedCommitFiles({})
      }
    } finally {
      setLoadingCommitFiles(false)
    }
  }

  const loadGitStatus = async (targetDir?: string, opts?: { forceRefreshDiff?: boolean }) => {
    if (!backend.isAvailable()) return
    const dir = targetDir ?? gitDir
    setLoadingGit(true)
    try {
      const [st, commits] = await Promise.all([
        backend.getWorkspaceGitChanges(dir),
        backend.getWorkspaceGitCommits(dir, 40).catch(() => [] as GitCommitSummary[]),
      ])
      setGitStatus(st)
      setGitCommits(commits)

      let nextFile = selectedGitFile
      if (st.files.length > 0) {
        nextFile = selectedGitFile && st.files.some((f) => f.path === selectedGitFile) ? selectedGitFile : st.files[0].path
        setSelectedGitFile(nextFile)
      } else {
        nextFile = null
        setSelectedGitFile(null)
        setGitFileDiff(null)
      }

      let nextHash = selectedCommitHash
      if (commits.length > 0) {
        nextHash = selectedCommitHash && commits.some((c) => c.hash === selectedCommitHash) ? selectedCommitHash : commits[0].hash
        setSelectedCommitHash(nextHash)
      } else {
        nextHash = null
        setSelectedCommitHash(null)
        setCommitFilesResult(null)
        setExpandedCommitFiles({})
      }

      const resolvedDir = st.repo_dir || dir
      if (opts?.forceRefreshDiff) {
        if (gitView === 'working' && nextFile) await fetchGitWorkingDiff(resolvedDir, nextFile, true)
        else if (gitView === 'commits' && nextHash) await fetchGitCommitFiles(resolvedDir, nextHash, true)
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setLoadingGit(false)
    }
  }

  useEffect(() => { void loadGitStatus() }, [])

  useEffect(() => {
    if (!selectedGitFile || gitView !== 'working') return
    void fetchGitWorkingDiff(gitStatus?.repo_dir || gitDir, selectedGitFile, false)
  }, [selectedGitFile, gitView, gitStatus?.repo_dir])

  useEffect(() => {
    if (!selectedCommitHash || gitView !== 'commits') return
    void fetchGitCommitFiles(gitStatus?.repo_dir || gitDir, selectedCommitHash, false)
  }, [selectedCommitHash, gitView, gitStatus?.repo_dir])

  useEffect(() => {
    refreshRef.current = async () => {
      await loadGitStatus(undefined, { forceRefreshDiff: true })
    }
    return () => { refreshRef.current = null }
  })

  const handleJumpToCommit = (commitHash: string) => {
    setSelectedCommitHash(commitHash)
    setGitView('commits')
  }

  const handlePickGitDir = async () => {
    try {
      const picked = await backend.pickWorkspaceDirectory()
      if (!picked) return
      setGitDir(picked)
      setSelectedGitFile(null)
      setSelectedCommitHash(null)
      setGitFileDiff(null)
      setCommitFilesResult(null)
      setExpandedCommitFiles({})
      await loadGitStatus(picked)
    } catch (e) {
      onNotify('err', String(e))
    }
  }

  return (
    <div className="flex flex-1 flex-col gap-3">
      <div className="neko-card flex flex-wrap items-center gap-2.5 py-2.5 px-3.5 text-xs">
        <span className="font-semibold shrink-0">检查仓库:</span>
        {gitDirPresets.length > 0 && (
          <NekoSelect<string>
            value={gitDirPresets.some((p) => p.path === gitDir) ? gitDir : '__custom__'}
            onChange={(val) => {
              if (val !== '__custom__') {
                setGitDir(val)
                setSelectedGitFile(null)
                setSelectedCommitHash(null)
                setGitFileDiff(null)
                setCommitFilesResult(null)
    setExpandedCommitFiles({})
                loadGitStatus(val)
              }
            }}
            ariaLabel="选择检查的 Git 仓库"
            style={{ minWidth: 168 }}
            options={[
              ...gitDirPresets.map((p) => ({ value: p.path, label: p.label })),
              ...(!gitDirPresets.some((p) => p.path === gitDir)
                ? [{ value: '__custom__', label: '自定义目录' }]
                : []),
            ]}
          />
        )}
        <code
          className="mono flex-1 truncate rounded-lg px-2.5 py-1.5 text-[11px] select-text"
          style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
          data-tooltip={gitStatus?.repo_dir || gitDir}
        >
          {gitStatus?.repo_dir || gitDir || '未选择目录'}
        </code>
        {gitStatus?.is_git_repo && (
          <span
            className="mono rounded-full px-2.5 py-0.5 text-[11px] font-bold shrink-0"
            style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
          >
            {gitStatus.branch} @ {gitStatus.head_short}
          </span>
        )}
        <div className="neko-modes shrink-0">
          <button
            type="button"
            aria-pressed={gitView === 'working'}
            onClick={() => setGitView('working')}
          >
            <FileDiff className="mr-1 inline h-3 w-3" /> 未提交改动
            {gitStatus?.is_git_repo ? ` (${gitStatus.files.length})` : ''}
          </button>
          <button
            type="button"
            aria-pressed={gitView === 'commits'}
            onClick={() => setGitView('commits')}
          >
            <GitCommitHorizontal className="mr-1 inline h-3 w-3" /> 提交记录
            {gitCommits.length > 0 ? ` (${gitCommits.length})` : ''}
          </button>
        </div>
        <button
          type="button"
          onClick={handlePickGitDir}
          className="neko-btn neko-btn-soft py-1.5 px-2.5 text-xs shrink-0"
        >
          <FolderOpen className="h-3.5 w-3.5" /> 选择目录
        </button>
      </div>

      {gitStatus && !gitStatus.is_git_repo ? (
        <div className="neko-card flex flex-1 flex-col items-center justify-center gap-3 py-14 text-center text-xs min-h-[380px]">
          <div
            className="flex h-12 w-12 items-center justify-center rounded-2xl"
            style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
          >
            <GitBranch className="h-6 w-6" />
          </div>
          <div className="font-bold text-sm">当前目录不是 Git 仓库</div>
          <div className="max-w-md" style={{ color: 'var(--muted)' }}>
            {gitStatus.error || '可点击下方或右上角「选择目录」切换任意本地 Git 项目进行改动检查'}
          </div>
          <button
            type="button"
            onClick={handlePickGitDir}
            className="neko-btn neko-btn-primary py-1.5 px-3.5 text-xs"
          >
            <FolderOpen className="h-3.5 w-3.5" /> 选择本地 Git 目录
          </button>
        </div>
      ) : gitView === 'working' ? (
        (() => {
          const isInitialLoading = !gitStatus && loadingGit
          const isWorkingClean = Boolean(gitStatus && gitStatus.files.length === 0)
          return (
            <div className="grid flex-1 grid-cols-1 items-stretch gap-3.5 lg:grid-cols-12">
              <div className="neko-card relative flex min-h-[460px] flex-col overflow-hidden p-0 lg:col-span-4">
                {loadingGit && <div className="neko-loading-bar" />}
                <div
                  className="flex items-center justify-between px-3.5 py-2.5 text-[11px] font-bold"
                  style={{
                    background: 'var(--surface-soft)',
                    borderBottom: '1px solid var(--line)',
                    color: 'var(--muted)',
                  }}
                >
                  <span>未提交变动文件 ({gitStatus?.files?.length ?? 0})</span>
                  {loadingGit && <Loader2 className="h-3 w-3 animate-spin" />}
                </div>
                <div
                  className={
                    isInitialLoading || isWorkingClean || !gitStatus
                      ? 'flex flex-1 flex-col items-center justify-center gap-3 px-5 py-10 text-center'
                      : 'min-h-0 flex-1 max-h-[calc(100vh-275px)] overflow-y-auto'
                  }
                >
                  {isInitialLoading ? (
                    <div className="flex flex-col items-center justify-center gap-2.5 text-xs" style={{ color: 'var(--muted)' }}>
                      <Loader2 className="h-5 w-5 animate-spin" style={{ color: 'var(--accent)' }} />
                      <span>正在扫描 Git 仓库状态...</span>
                    </div>
                  ) : !gitStatus || gitStatus.files.length === 0 ? (
                    <>
                      <div
                        className="flex h-11 w-11 items-center justify-center rounded-2xl"
                        style={{
                          background: 'var(--good-soft)',
                          color: 'var(--good)',
                          border: '1px solid rgba(14, 165, 122, 0.24)',
                        }}
                      >
                        <CheckCircle2 className="h-5 w-5" />
                      </div>
                      <div className="space-y-1">
                        <div className="text-[13.5px] font-bold">工作区完全干净</div>
                        <div className="text-[11.5px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                          暂无未提交修改、暂存改动或未跟踪文件，当前代码与最新提交保持一致。
                        </div>
                      </div>
                      {gitStatus?.is_git_repo && (
                        <div
                          className="mono rounded-full px-2.5 py-1 text-[11px] font-semibold"
                          style={{
                            background: 'var(--surface-soft)',
                            border: '1px solid var(--line)',
                            color: 'var(--muted)',
                          }}
                        >
                          {gitStatus.branch} @ {gitStatus.head_short}
                        </div>
                      )}
                      {gitCommits.length > 0 && (
                        <button
                          type="button"
                          onClick={() => setGitView('commits')}
                          className="neko-btn neko-btn-soft mt-1 py-1.5 px-3 text-xs"
                        >
                          <GitCommitHorizontal className="h-3.5 w-3.5" />
                          浏览 {gitCommits.length} 条提交记录
                        </button>
                      )}
                    </>
                  ) : (
                    gitStatus.files.map((f) => {
                      const badge = gitStatusBadge(f.status)
                      const active = selectedGitFile === f.path
                      return (
                        <button
                          key={f.path}
                          type="button"
                          onClick={() => setSelectedGitFile(f.path)}
                          className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left text-xs transition"
                          style={{
                            background: active ? 'var(--accent-soft)' : 'transparent',
                            borderBottom: '1px solid var(--line)',
                          }}
                        >
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              className="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                              style={{ background: badge.bg, color: badge.color }}
                            >
                              {badge.label}
                            </span>
                            <span className="mono truncate text-[11.5px]" data-tooltip={f.path}>
                              {f.path}
                            </span>
                          </div>
                          {(f.additions > 0 || f.deletions > 0) && (
                            <span className="mono shrink-0 text-[10.5px] font-bold">
                              <span style={{ color: 'var(--good)' }}>+{f.additions}</span>{' '}
                              <span style={{ color: 'var(--bad)' }}>-{f.deletions}</span>
                            </span>
                          )}
                        </button>
                      )
                    })
                  )}
                </div>
              </div>

              <div
                className={`neko-card relative flex min-h-[460px] flex-col overflow-hidden lg:col-span-8 ${
                  isWorkingClean ? 'gap-4' : 'gap-2.5'
                }`}
              >
                {loadingGitDiff && gitFileDiff && <PanelLoadingOverlay label="正在刷新 Git Diff..." />}
                {isInitialLoading ? (
                  <DiffSkeleton label="正在加载仓库状态与最近提交速览..." fillHeight variant="overview" />
                ) : selectedGitFile ? (
                  <>
                    <div className="flex items-center justify-between gap-2 text-xs">
                      <code className="mono font-bold break-all select-text">{selectedGitFile}</code>
                      <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                        工作区对比 HEAD
                      </span>
                    </div>
                    {loadingGitDiff && !gitFileDiff ? (
                      <DiffSkeleton label="正在读取 Git Diff..." fillHeight />
                    ) : (
                      <DiffViewer
                        lines={gitFileDiff?.lines ?? []}
                        images={gitFileDiff?.images}
                        truncated={gitFileDiff?.truncated}
                        note={gitFileDiff?.note}
                        maxHeightClass="max-h-[calc(100vh-305px)]"
                        fillHeight
                      />
                    )}
                  </>
                ) : isWorkingClean ? (
                  <>
                    {/* Repository Clean Summary Strip */}
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                      <div className="neko-subbox px-3.5 py-2.5 space-y-0.5">
                        <div className="text-[10.5px] font-semibold" style={{ color: 'var(--muted)' }}>
                          当前分支
                        </div>
                        <div className="mono flex items-center gap-1.5 text-xs font-bold truncate">
                          <GitBranch className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                          <span className="truncate">{gitStatus?.branch || '-'}</span>
                        </div>
                      </div>
                      <div className="neko-subbox px-3.5 py-2.5 space-y-0.5">
                        <div className="text-[10.5px] font-semibold" style={{ color: 'var(--muted)' }}>
                          最新提交 HEAD
                        </div>
                        <div className="mono flex items-center gap-1.5 text-xs font-bold">
                          <Sparkles className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--good)' }} />
                          <span>{gitStatus?.head_short || '-'}</span>
                          <span
                            className="rounded-full px-1.5 py-0.5 text-[9.5px] font-bold"
                            style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                          >
                            已同步
                          </span>
                        </div>
                      </div>
                      <div className="neko-subbox px-3.5 py-2.5 space-y-0.5">
                        <div className="text-[10.5px] font-semibold" style={{ color: 'var(--muted)' }}>
                          本地提交历史
                        </div>
                        <div className="mono flex items-center gap-1.5 text-xs font-bold">
                          <GitCommitHorizontal
                            className="h-3.5 w-3.5 shrink-0"
                            style={{ color: 'var(--accent-2)' }}
                          />
                          <span>{gitCommits.length} 条记录</span>
                        </div>
                      </div>
                    </div>

                    {/* Recent Commits Quick-Jump Panel */}
                    <div className="flex flex-1 flex-col gap-2">
                      <div className="flex items-center justify-between gap-2">
                        <div className="text-xs font-bold">最近提交速览（点击直接查看 Commit Diff）</div>
                        {gitCommits.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setGitView('commits')}
                            className="inline-flex items-center gap-1 text-[11.5px] font-semibold transition hover:opacity-80"
                            style={{ color: 'var(--accent)', background: 'transparent', border: 0, cursor: 'pointer' }}
                          >
                            查看全部 ({gitCommits.length}) <ArrowRight className="h-3 w-3" />
                          </button>
                        )}
                      </div>

                      {gitCommits.length === 0 ? (
                        <div
                          className="neko-subbox flex flex-1 items-center justify-center p-6 text-xs"
                          style={{ color: 'var(--muted)' }}
                        >
                          {loadingGit ? '正在加载仓库最近提交...' : '当前仓库暂无本地提交记录'}
                        </div>
                      ) : (
                        <div className="space-y-1.5">
                          {gitCommits.slice(0, 5).map((c) => (
                            <button
                              key={c.hash}
                              type="button"
                              onClick={() => handleJumpToCommit(c.hash)}
                              className="group flex w-full items-center justify-between gap-3 rounded-xl px-3.5 py-2.5 text-left text-xs transition hover:brightness-[0.98]"
                              style={{
                                background: 'var(--surface-soft)',
                                border: '1px solid var(--line)',
                              }}
                            >
                              <div className="min-w-0 flex-1 space-y-1">
                                <div className="flex items-center gap-2 min-w-0">
                                  <code
                                    className="mono shrink-0 rounded px-1.5 py-0.5 text-[10.5px] font-bold"
                                    style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                                  >
                                    {c.short_hash}
                                  </code>
                                  <span className="truncate font-semibold" data-tooltip={c.subject}>
                                    {c.subject}
                                  </span>
                                </div>
                                <div
                                  className="flex flex-wrap items-center gap-3 text-[10.5px]"
                                  style={{ color: 'var(--muted)' }}
                                >
                                  <span>{c.author}</span>
                                  <span className="mono">{c.date}</span>
                                  {c.stat && <span className="mono truncate">{c.stat}</span>}
                                </div>
                              </div>
                              <span
                                className="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-semibold opacity-75 transition group-hover:opacity-100"
                                style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                              >
                                查看 Diff <ArrowRight className="h-3 w-3" />
                              </span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  </>
                ) : (
                  <div className="flex flex-1 items-center justify-center py-16 text-center text-xs" style={{ color: 'var(--muted)' }}>
                    在左侧选择变动文件查看实时 Git Diff
                  </div>
                )}
              </div>
            </div>
          )
        })()
      ) : (
        <div className="grid flex-1 grid-cols-1 items-stretch gap-3.5 lg:grid-cols-12">
          <div className="neko-card relative flex min-h-[460px] flex-col overflow-hidden p-0 lg:col-span-4">
            {loadingGit && <div className="neko-loading-bar" />}
            <div
              className="flex items-center justify-between px-3.5 py-2.5 text-[11px] font-bold"
              style={{
                background: 'var(--surface-soft)',
                borderBottom: '1px solid var(--line)',
                color: 'var(--muted)',
              }}
            >
              <span>本地提交记录 ({gitCommits.length})</span>
              {loadingGit && <Loader2 className="h-3 w-3 animate-spin" />}
            </div>
            <div className="min-h-0 flex-1 max-h-[calc(100vh-275px)] overflow-y-auto p-2 space-y-1.5">
              {gitCommits.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-2.5 px-4 py-12 text-center text-xs" style={{ color: 'var(--muted)' }}>
                  {loadingGit && <Loader2 className="h-5 w-5 animate-spin" style={{ color: 'var(--accent)' }} />}
                  <span>{loadingGit ? '正在加载提交历史...' : '暂无本地提交记录'}</span>
                </div>
              ) : (
                gitCommits.map((c) => {
                  const active = selectedCommitHash === c.hash
                  return (
                    <button
                      key={c.hash}
                      type="button"
                      onClick={() => setSelectedCommitHash(c.hash)}
                      className="w-full rounded-xl px-3 py-2.5 text-left text-xs transition hover:opacity-95"
                      style={{
                        background: active ? 'var(--accent-soft)' : 'var(--surface-soft)',
                        border: active ? '1px solid var(--line-strong)' : '1px solid var(--line)',
                      }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <code
                          className="mono rounded px-1.5 py-0.5 text-[10.5px] font-bold"
                          style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                        >
                          {c.short_hash}
                        </code>
                        <span className="mono text-[10.5px]" style={{ color: 'var(--muted)' }}>
                          {c.date}
                        </span>
                      </div>
                      <div className="mt-1 font-semibold leading-snug line-clamp-2" data-tooltip={c.subject}>
                        {c.subject}
                      </div>
                      <div className="mt-1 flex items-center justify-between gap-2 text-[10.5px]" style={{ color: 'var(--muted)' }}>
                        <span className="truncate">{c.author}</span>
                        {c.stat && <span className="mono truncate">{c.stat}</span>}
                      </div>
                    </button>
                  )
                })
              )}
            </div>
          </div>

          <div className="neko-card relative flex min-h-[460px] flex-col gap-3 overflow-hidden lg:col-span-8">
            {loadingCommitFiles && commitFilesResult && (
              <PanelLoadingOverlay label="正在加载提交文件列表..." />
            )}
            {(() => {
              const activeCommit = gitCommits.find((c) => c.hash === selectedCommitHash)
              if (!activeCommit) {
                if (loadingGit) {
                  return <DiffSkeleton label="正在加载本地提交历史..." fillHeight variant="overview" />
                }
                return (
                  <div className="flex flex-1 items-center justify-center py-16 text-center text-xs" style={{ color: 'var(--muted)' }}>
                    在左侧选择一条提交记录按文件懒加载查看 Commit Diff
                  </div>
                )
              }
              const activeRepoDir = commitFilesResult?.repo_dir || gitStatus?.repo_dir || gitDir
              const allFiles = commitFilesResult?.hash === activeCommit.hash ? commitFilesResult.files : []
              const q = commitFileSearch.trim().toLowerCase()
              const filteredFiles = q
                ? allFiles.filter(
                    (f) =>
                      f.path.toLowerCase().includes(q) ||
                      (f.old_path && f.old_path.toLowerCase().includes(q)),
                  )
                : allFiles
              const shownFiles = filteredFiles.slice(0, visibleCommitFileLimit)
              const hiddenFileCount = Math.max(0, filteredFiles.length - shownFiles.length)
              const totalAdds = allFiles.reduce((acc, f) => acc + (f.additions || 0), 0)
              const totalDels = allFiles.reduce((acc, f) => acc + (f.deletions || 0), 0)
              const expandedCount = Object.entries(expandedCommitFiles).filter(
                ([k, v]) => v && k.startsWith(`${activeCommit.hash}::`),
              ).length

              return (
                <>
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <code
                        className="mono rounded px-2 py-0.5 text-[11px] font-bold"
                        style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                      >
                        {activeCommit.short_hash}
                      </code>
                      <span className="text-xs font-bold break-words select-text">
                        {activeCommit.subject}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]" style={{ color: 'var(--muted)' }}>
                      <div className="flex flex-wrap items-center gap-3">
                        <span>作者: {activeCommit.author}</span>
                        <span className="mono">{activeCommit.date}</span>
                        {allFiles.length > 0 ? (
                          <span className="mono">
                            {allFiles.length} 个改动文件{' '}
                            <span style={{ color: 'var(--good)' }}>+{totalAdds}</span>{' '}
                            <span style={{ color: 'var(--bad)' }}>-{totalDels}</span>
                          </span>
                        ) : (
                          activeCommit.stat && <span className="mono">{activeCommit.stat}</span>
                        )}
                      </div>
                      {expandedCount > 0 && (
                        <button
                          type="button"
                          onClick={() => setExpandedCommitFiles({})}
                          className="neko-btn neko-btn-soft py-0.5 px-2 text-[10.5px]"
                        >
                          全部折叠 ({expandedCount})
                        </button>
                      )}
                    </div>
                  </div>

                  {allFiles.length >= 6 && (
                    <div className="relative">
                      <Search
                        className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5"
                        style={{ color: 'var(--muted)' }}
                      />
                      <input
                        type="text"
                        value={commitFileSearch}
                        onChange={(e) => {
                          setCommitFileSearch(e.target.value)
                          setVisibleCommitFileLimit(40)
                        }}
                        placeholder={`筛选当前提交的 ${allFiles.length} 个改动文件（按路径搜索，点击单文件按需懒加载 Diff）...`}
                        className="neko-input neko-input-with-icon w-full text-xs"
                      />
                    </div>
                  )}

                  {loadingCommitFiles && allFiles.length === 0 ? (
                    <DiffSkeleton label="正在读取提交改动文件清单..." fillHeight />
                  ) : commitFilesResult?.error ? (
                    <div className="neko-subbox px-4 py-8 text-center text-xs" style={{ color: 'var(--bad)' }}>
                      {commitFilesResult.error}
                    </div>
                  ) : filteredFiles.length === 0 ? (
                    <div className="neko-subbox px-4 py-8 text-center text-xs" style={{ color: 'var(--muted)' }}>
                      {allFiles.length === 0 ? '该提交无文件改动' : '未匹配到符合条件的文件路径'}
                    </div>
                  ) : (
                    <div className="max-h-[52vh] space-y-2 overflow-y-auto pr-0.5">
                      {shownFiles.map((file) => {
                        const badge = gitStatusBadge(file.status)
                        const fileKey = `${activeCommit.hash}::${file.path}`
                        const diffCacheKey = `${activeRepoDir}::${activeCommit.hash}::${file.path}`
                        const isExpanded = Boolean(expandedCommitFiles[fileKey])
                        const isLoadingThis = Boolean(loadingCommitFileMap[diffCacheKey])
                        const fileDiff = commitFileDiffs[diffCacheKey]

                        return (
                          <div
                            key={fileKey}
                            className="overflow-hidden rounded-xl transition"
                            style={{
                              border: isExpanded
                                ? '1px solid var(--line-strong)'
                                : '1px solid var(--line)',
                              background: 'var(--surface-soft)',
                            }}
                          >
                            <button
                              type="button"
                              onClick={() => toggleCommitFileExpand(activeRepoDir, activeCommit.hash, file)}
                              className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-xs transition hover:opacity-95"
                              style={{
                                background: isExpanded ? 'var(--surface-strong)' : 'transparent',
                                borderBottom: isExpanded ? '1px solid var(--line)' : undefined,
                                cursor: 'pointer',
                              }}
                            >
                              <div className="flex items-center gap-2 min-w-0 flex-1">
                                {isExpanded ? (
                                  <ChevronDown className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                                ) : (
                                  <ChevronRight className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--muted)' }} />
                                )}
                                <span
                                  className="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                                  style={{ background: badge.bg, color: badge.color }}
                                >
                                  {badge.label}
                                </span>
                                {file.is_image && (
                                  <ImageIcon className="h-3.5 w-3.5 shrink-0" style={{ color: 'var(--accent)' }} />
                                )}
                                <code
                                  className="mono truncate text-[11.5px] font-semibold"
                                  data-tooltip={
                                    file.old_path ? `${file.old_path} → ${file.path}` : file.path
                                  }
                                >
                                  {file.old_path ? `${file.old_path} → ${file.path}` : file.path}
                                </code>
                              </div>
                              <div className="flex shrink-0 items-center gap-2 text-[10.5px]">
                                {file.is_image ? (
                                  <span
                                    className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                                    style={{ background: 'var(--accent-soft)', color: 'var(--accent)' }}
                                  >
                                    图片
                                  </span>
                                ) : file.is_binary ? (
                                  <span
                                    className="rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                                    style={{ background: 'var(--surface-strong)', color: 'var(--muted)' }}
                                  >
                                    二进制
                                  </span>
                                ) : (
                                  <span className="mono font-bold">
                                    {file.additions > 0 && (
                                      <span style={{ color: 'var(--good)' }}>+{file.additions}</span>
                                    )}
                                    {file.additions > 0 && file.deletions > 0 ? ' ' : ''}
                                    {file.deletions > 0 && (
                                      <span style={{ color: 'var(--bad)' }}>-{file.deletions}</span>
                                    )}
                                  </span>
                                )}
                                {isLoadingThis && (
                                  <Loader2 className="h-3 w-3 animate-spin" style={{ color: 'var(--accent)' }} />
                                )}
                              </div>
                            </button>

                            {isExpanded && (
                              <div className="p-2.5">
                                {isLoadingThis && !fileDiff ? (
                                  <DiffSkeleton label={`正在按需加载 ${file.path} 差异...`} />
                                ) : (
                                  <DiffViewer
                                    lines={fileDiff?.lines ?? []}
                                    images={fileDiff?.images}
                                    truncated={fileDiff?.truncated}
                                    note={fileDiff?.note}
                                    maxHeightClass="max-h-[42vh]"
                                  />
                                )}
                              </div>
                            )}
                          </div>
                        )
                      })}

                      {hiddenFileCount > 0 && (
                        <div className="flex items-center justify-center gap-2 py-2">
                          <button
                            type="button"
                            onClick={() => setVisibleCommitFileLimit((prev) => prev + 40)}
                            className="neko-btn neko-btn-soft py-1 px-3 text-[11px]"
                          >
                            加载更多文件（还有 {hiddenFileCount} 个）
                          </button>
                          <button
                            type="button"
                            onClick={() => setVisibleCommitFileLimit(filteredFiles.length)}
                            className="neko-btn neko-btn-soft py-1 px-3 text-[11px]"
                          >
                            列出全部 {filteredFiles.length} 个文件
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </>
              )
            })()}
          </div>
        </div>
      )}
    </div>
  )
}
