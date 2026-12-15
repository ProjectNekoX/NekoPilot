import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  ArrowRight,
  Calendar,
  CheckCheck,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileDiff,
  FileText,
  Folder,
  FolderOpen,
  GitBranch,
  GitCommitHorizontal,
  HardDrive,
  Image as ImageIcon,
  Loader2,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
} from 'lucide-react'
import type {
  AppConfig,
  AuditDateEntry,
  AuditEvent,
  FileChangeDiff,
  FileChangeRecord,
  GitCommitFileItem,
  GitCommitFilesResult,
  GitCommitSummary,
  GitDiffResult,
  GitRepoChanges,
  TrashItem,
} from '../types'
import { backend } from '../wailsBridge'
import DiffViewer from '../components/DiffViewer'
import NekoSelect from '../components/NekoSelect'
import ConfirmModal, { type ConfirmModalState } from '../components/ConfirmModal'

interface Props {
  events: AuditEvent[]
  config: AppConfig | null
  onReload: () => void
  onNotify: (type: 'ok' | 'err', text: string) => void
}

type AuditSubTab = 'stream' | 'changes' | 'trash' | 'git'
type ChangeFilter = 'all' | 'pending' | 'reviewed' | 'rolled_back'

function formatLocalTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso.slice(11, 19)
  }
  return d.toLocaleTimeString('zh-CN', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function formatLocalDateTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso
  }
  return d.toLocaleString('zh-CN', {
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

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

function actionBadge(action: string): { label: string; bg: string; color: string } {
  switch (action) {
    case 'create':
      return { label: '新建', bg: 'var(--good-soft)', color: 'var(--good)' }
    case 'modify':
      return { label: '修改', bg: 'var(--accent-soft)', color: 'var(--accent)' }
    case 'move':
      return { label: '移动', bg: 'var(--warn-soft)', color: 'var(--warn)' }
    case 'delete':
      return { label: '删除', bg: 'var(--bad-soft)', color: 'var(--bad)' }
    default:
      return { label: action, bg: 'var(--surface-soft)', color: 'var(--muted)' }
  }
}

function gitStatusBadge(status: string): { label: string; bg: string; color: string } {
  switch (status) {
    case 'A':
    case '?':
      return { label: status === '?' ? '未跟踪' : '新增', bg: 'var(--good-soft)', color: 'var(--good)' }
    case 'D':
      return { label: '删除', bg: 'var(--bad-soft)', color: 'var(--bad)' }
    case 'R':
      return { label: '重命名', bg: 'var(--warn-soft)', color: 'var(--warn)' }
    default:
      return { label: '修改', bg: 'var(--accent-soft)', color: 'var(--accent)' }
  }
}

function DiffSkeleton({ label = '正在加载差异内容...' }: { label?: string }) {
  return (
    <div
      className="rounded-xl p-4 space-y-3"
      style={{ border: '1px solid var(--line)', background: 'var(--surface-soft)' }}
    >
      <div className="flex items-center gap-2 text-xs font-medium" style={{ color: 'var(--accent)' }}>
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        <span>{label}</span>
      </div>
      <div className="space-y-2.5 pt-1">
        <div className="neko-skeleton-line w-2/5" />
        <div className="neko-skeleton-line w-4/5" />
        <div className="neko-skeleton-line w-3/4" />
        <div className="neko-skeleton-line w-11/12" />
        <div className="neko-skeleton-line w-2/3" />
        <div className="neko-skeleton-line w-5/6" />
      </div>
    </div>
  )
}

function PanelLoadingOverlay({ label }: { label: string }) {
  return (
    <>
      <div className="neko-loading-bar" />
      <div className="neko-loading-overlay">
        <div
          className="inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-xs font-semibold shadow-sm"
          style={{
            background: 'var(--surface-strong)',
            border: '1px solid var(--line-strong)',
            color: 'var(--accent)',
          }}
        >
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          <span>{label}</span>
        </div>
      </div>
    </>
  )
}

function getLocalTodayStr(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export default function AuditLogs({ events, config, onReload, onNotify }: Props) {
  const [subTab, setSubTab] = useState<AuditSubTab>('stream')
  const [refreshing, setRefreshing] = useState(false)

  // 1. Audit stream filters & daily log selector
  const [query, setQuery] = useState('')
  const [moduleFilter, setModuleFilter] = useState('all')
  const [decisionFilter, setDecisionFilter] = useState('all')
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [auditToday, setAuditToday] = useState<string>(() => getLocalTodayStr())
  const [auditDates, setAuditDates] = useState<AuditDateEntry[]>([])
  const [selectedAuditDate, setSelectedAuditDate] = useState<string>('')
  const [historicalEvents, setHistoricalEvents] = useState<AuditEvent[]>([])
  const [loadingAuditDate, setLoadingAuditDate] = useState(false)

  // 2. AI File Changes + Diff + Review + Rollback
  const [changes, setChanges] = useState<FileChangeRecord[]>([])
  const [changeFilter, setChangeFilter] = useState<ChangeFilter>('all')
  const [loadingChanges, setLoadingChanges] = useState(false)
  const [selectedChangeId, setSelectedChangeId] = useState<string | null>(null)
  const [selectedDiff, setSelectedDiff] = useState<FileChangeDiff | null>(null)
  const [loadingDiff, setLoadingDiff] = useState(false)
  const [rollingBackId, setRollingBackId] = useState<string | null>(null)
  const [reviewingId, setReviewingId] = useState<string | null>(null)
  const [reviewingAll, setReviewingAll] = useState(false)
  const changeDiffCacheRef = useRef<Map<string, FileChangeDiff>>(new Map())

  // 3. Trash items
  const [trashItems, setTrashItems] = useState<TrashItem[]>([])
  const [loadingTrash, setLoadingTrash] = useState(false)
  const [trashSourceFilter, setTrashSourceFilter] = useState<'all' | 'workspace' | 'cache'>('all')
  const [trashQuery, setTrashQuery] = useState('')
  const [restoringPath, setRestoringPath] = useState<string | null>(null)
  const [deletingTrashPath, setDeletingTrashPath] = useState<string | null>(null)
  const [emptyingTrash, setEmptyingTrash] = useState(false)
  const [confirmState, setConfirmState] = useState<ConfirmModalState | null>(null)
  const [confirmBusy, setConfirmBusy] = useState(false)

  // 4. Workspace Git changes & commit history
  const [repoRoot, setRepoRoot] = useState('')
  const [gitDir, setGitDir] = useState('')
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

  const pendingReviewCount = useMemo(
    () => changes.filter((c) => !c.rolled_back && !c.reviewed).length,
    [changes],
  )

  const filteredChanges = useMemo(() => {
    switch (changeFilter) {
      case 'pending':
        return changes.filter((c) => !c.rolled_back && !c.reviewed)
      case 'reviewed':
        return changes.filter((c) => Boolean(c.reviewed) && !c.rolled_back)
      case 'rolled_back':
        return changes.filter((c) => c.rolled_back)
      default:
        return changes
    }
  }, [changes, changeFilter])

  const activeChangeMeta = useMemo(
    () => changes.find((c) => c.id === selectedChangeId) ?? null,
    [changes, selectedChangeId],
  )

  const trashStats = useMemo(() => {
    let totalBytes = 0
    let workspaceCount = 0
    let cacheCount = 0
    let dirCount = 0
    for (const item of trashItems) {
      totalBytes += item.size_bytes || 0
      if (item.source === 'cache_trash') cacheCount++
      else workspaceCount++
      if (item.is_dir) dirCount++
    }
    return { totalBytes, workspaceCount, cacheCount, dirCount }
  }, [trashItems])

  const filteredTrashItems = useMemo(() => {
    const q = trashQuery.trim().toLowerCase()
    return trashItems.filter((item) => {
      if (trashSourceFilter === 'workspace' && item.source === 'cache_trash') return false
      if (trashSourceFilter === 'cache' && item.source !== 'cache_trash') return false
      if (!q) return true
      return (
        (item.original_path || '').toLowerCase().includes(q) ||
        item.name.toLowerCase().includes(q) ||
        item.source.toLowerCase().includes(q)
      )
    })
  }, [trashItems, trashSourceFilter, trashQuery])

  const gitDirPresets = useMemo(() => {
    const list: { label: string; path: string }[] = []
    if (repoRoot) {
      list.push({ label: `NekoPilot 项目目录`, path: repoRoot })
    }
    const roots = config?.modules?.filesystem?.allowed_roots ?? {}
    for (const [alias, rootPath] of Object.entries(roots)) {
      if (rootPath && !list.some((x) => x.path === rootPath)) {
        list.push({ label: `工作区: ${alias}`, path: rootPath })
      }
    }
    return list
  }, [repoRoot, config])

  const fetchChangeDiff = async (changeId: string, force = false) => {
    if (!backend.isAvailable() || !changeId) return
    const cached = changeDiffCacheRef.current.get(changeId)
    if (cached && !force) {
      setSelectedDiff(cached)
      setLoadingDiff(false)
      return
    }
    setLoadingDiff(true)
    const startedAt = performance.now()
    try {
      const diff = await backend.getFileChangeDiff(changeId)
      changeDiffCacheRef.current.set(changeId, diff)
      if (force) {
        const elapsed = performance.now() - startedAt
        if (elapsed < 220) {
          await new Promise((r) => window.setTimeout(r, 220 - elapsed))
        }
      }
      setSelectedDiff(diff)
    } catch {
      if (!cached) {
        setSelectedDiff(null)
      }
    } finally {
      setLoadingDiff(false)
    }
  }

  const loadChanges = async (opts?: { silent?: boolean; forceRefreshDiff?: boolean }) => {
    if (!backend.isAvailable()) return
    if (!opts?.silent) {
      setLoadingChanges(true)
    }
    try {
      const list = await backend.getRecentFileChanges(100)
      setChanges(list)
      // Sync metadata of cached diffs in place so reviewed/rolled_back badges stay fresh without re-fetching
      for (const rec of list) {
        const cached = changeDiffCacheRef.current.get(rec.id)
        if (cached) {
          changeDiffCacheRef.current.set(rec.id, { ...cached, ...rec })
        }
      }
      let targetId = selectedChangeId
      if (list.length > 0 && (!targetId || !list.some((c) => c.id === targetId))) {
        targetId = list[0].id
        setSelectedChangeId(targetId)
      } else if (list.length === 0) {
        targetId = null
        setSelectedChangeId(null)
        setSelectedDiff(null)
      }
      if (opts?.forceRefreshDiff && targetId) {
        await fetchChangeDiff(targetId, true)
      }
    } catch {
      // Engine may not be running
    } finally {
      if (!opts?.silent) {
        setLoadingChanges(false)
      }
    }
  }

  const loadTrash = async (opts?: { silent?: boolean }) => {
    if (!backend.isAvailable()) return
    if (!opts?.silent) {
      setLoadingTrash(true)
    }
    try {
      const items = await backend.listTrashItems()
      setTrashItems(items)
    } catch {
      // Engine may not be running
    } finally {
      if (!opts?.silent) {
        setLoadingTrash(false)
      }
    }
  }

  const fetchGitWorkingDiff = async (dir: string, filePath: string, withMinAnim = false) => {
    if (!backend.isAvailable() || !filePath) return
    setLoadingGitDiff(true)
    const startedAt = performance.now()
    try {
      const diff = await backend.getWorkspaceGitFileDiff(dir, filePath)
      if (withMinAnim) {
        const elapsed = performance.now() - startedAt
        if (elapsed < 220) {
          await new Promise((r) => window.setTimeout(r, 220 - elapsed))
        }
      }
      setGitFileDiff(diff)
    } catch {
      // Keep previous diff on transient error
    } finally {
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
      const diff = await backend.getWorkspaceGitCommitFileDiff(
        dir,
        hash,
        file.path,
        file.old_path || '',
      )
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
    if (willExpand) {
      void fetchSingleCommitFileDiff(dir, hash, file, false)
    }
  }

  const fetchGitCommitFiles = async (dir: string, hash: string, force = false) => {
    if (!backend.isAvailable() || !hash) return
    const cacheKey = `${dir}::${hash}`
    const cached = commitFilesCacheRef.current.get(cacheKey)
    setCommitFileSearch('')
    setVisibleCommitFileLimit(40)

    const applyResult = (res: GitCommitFilesResult) => {
      setCommitFilesResult(res)
      // Lazy-load UX: auto-expand only the first file (if present) so large multi-file commits open instantly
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
        nextFile =
          selectedGitFile && st.files.some((f) => f.path === selectedGitFile)
            ? selectedGitFile
            : st.files[0].path
        setSelectedGitFile(nextFile)
      } else {
        nextFile = null
        setSelectedGitFile(null)
        setGitFileDiff(null)
      }

      let nextHash = selectedCommitHash
      if (commits.length > 0) {
        nextHash =
          selectedCommitHash && commits.some((c) => c.hash === selectedCommitHash)
            ? selectedCommitHash
            : commits[0].hash
        setSelectedCommitHash(nextHash)
      } else {
        nextHash = null
        setSelectedCommitHash(null)
        setCommitFilesResult(null)
        setExpandedCommitFiles({})
      }

      const resolvedDir = st.repo_dir || dir
      if (opts?.forceRefreshDiff) {
        if (gitView === 'working' && nextFile) {
          await fetchGitWorkingDiff(resolvedDir, nextFile, true)
        } else if (gitView === 'commits' && nextHash) {
          await fetchGitCommitFiles(resolvedDir, nextHash, true)
        }
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setLoadingGit(false)
    }
  }

  const loadAuditDates = async () => {
    if (!backend.isAvailable()) return
    try {
      const res = await backend.getAuditDates()
      const today = res.today || getLocalTodayStr()
      setAuditToday(today)
      setAuditDates(res.dates ?? [])
      setSelectedAuditDate((prev) => prev || today)
    } catch {
      // Engine may not be running
    }
  }

  const loadAuditForDate = async (dateStr: string) => {
    if (!backend.isAvailable() || !dateStr) return
    setLoadingAuditDate(true)
    try {
      const evs = await backend.getAuditByDate(dateStr, 500, '', '')
      setHistoricalEvents([...evs].reverse())
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setLoadingAuditDate(false)
    }
  }

  // Initial mount: preload repo root + daily audit dates + file change badge count + trash count silently
  useEffect(() => {
    if (!backend.isAvailable()) return
    backend
      .getRepoRoot()
      .then((root) => {
        setRepoRoot(root)
        setGitDir((prev) => prev || root)
      })
      .catch(() => {})
    loadAuditDates()
    loadChanges({ silent: true })
    loadTrash({ silent: true })
  }, [])

  // Load tab data on sub-tab switch
  useEffect(() => {
    if (subTab === 'stream') {
      loadAuditDates()
    } else if (subTab === 'changes') {
      loadChanges({ silent: changes.length > 0 })
    } else if (subTab === 'trash') {
      loadTrash({ silent: trashItems.length > 0 })
    } else if (subTab === 'git') {
      loadGitStatus()
    }
  }, [subTab])

  const effectiveAuditDate = selectedAuditDate || auditToday
  const isViewingToday = effectiveAuditDate === auditToday

  // Load historical date events whenever user switches away from today
  useEffect(() => {
    if (subTab !== 'stream') return
    setExpandedId(null)
    if (isViewingToday) {
      return
    }
    loadAuditForDate(effectiveAuditDate)
  }, [effectiveAuditDate, isViewingToday, subTab])

  // Silently refresh file changes when new filesystem audit events arrive (no diff flicker!)
  const fsEventCount = useMemo(
    () => events.filter((e) => e.module === 'filesystem').length,
    [events],
  )
  const prevFsEventCountRef = useRef<number>(fsEventCount)
  useEffect(() => {
    if (fsEventCount !== prevFsEventCountRef.current) {
      prevFsEventCountRef.current = fsEventCount
      loadChanges({ silent: true })
      if (subTab === 'trash') {
        loadTrash({ silent: true })
      }
    }
  }, [fsEventCount, subTab])

  // Keep selectedChangeId valid when filter changes
  useEffect(() => {
    if (subTab !== 'changes') return
    if (filteredChanges.length === 0) return
    if (!selectedChangeId || !filteredChanges.some((c) => c.id === selectedChangeId)) {
      setSelectedChangeId(filteredChanges[0].id)
    }
  }, [changeFilter, filteredChanges, subTab])

  // Fetch file change diff ONLY when selectedChangeId changes (never on unrelated list updates)
  useEffect(() => {
    if (!selectedChangeId || subTab !== 'changes') return
    fetchChangeDiff(selectedChangeId, false)
  }, [selectedChangeId, subTab])

  // Keep selectedDiff metadata in sync with latest changes record without flickering
  useEffect(() => {
    if (!activeChangeMeta) return
    setSelectedDiff((prev) =>
      prev && prev.id === activeChangeMeta.id ? { ...prev, ...activeChangeMeta } : prev,
    )
  }, [activeChangeMeta])

  // Fetch git working file diff when selected file or view changes
  useEffect(() => {
    if (!selectedGitFile || subTab !== 'git' || gitView !== 'working') return
    fetchGitWorkingDiff(gitStatus?.repo_dir || gitDir, selectedGitFile, false)
  }, [selectedGitFile, subTab, gitView, gitStatus?.repo_dir])

  // Fetch git commit diff when selected commit or view changes
  useEffect(() => {
    if (!selectedCommitHash || subTab !== 'git' || gitView !== 'commits') return
    fetchGitCommitFiles(gitStatus?.repo_dir || gitDir, selectedCommitHash, false)
  }, [selectedCommitHash, subTab, gitView, gitStatus?.repo_dir])

  const handleReviewChange = async (rec: FileChangeRecord, nextReviewed: boolean) => {
    setReviewingId(rec.id)
    try {
      const res = await backend.reviewFileChange(rec.id, nextReviewed)
      const updated = res.record
      setChanges((prev) => prev.map((c) => (c.id === updated.id ? { ...c, ...updated } : c)))
      const cached = changeDiffCacheRef.current.get(updated.id)
      if (cached) {
        changeDiffCacheRef.current.set(updated.id, { ...cached, ...updated })
      }
      setSelectedDiff((prev) => (prev && prev.id === updated.id ? { ...prev, ...updated } : prev))
      onNotify('ok', res.detail || (nextReviewed ? '已标记检查通过' : '已取消通过状态'))

      // If user is reviewing in "pending" filter, smoothly advance to next pending change
      if (nextReviewed && changeFilter === 'pending') {
        const nextPending = changes.find(
          (c) => c.id !== rec.id && !c.rolled_back && !c.reviewed,
        )
        if (nextPending) {
          setSelectedChangeId(nextPending.id)
        }
      }
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setReviewingId(null)
    }
  }

  const handleReviewAll = async () => {
    if (pendingReviewCount === 0) return
    setReviewingAll(true)
    try {
      const res = await backend.reviewAllFileChanges()
      onNotify('ok', res.detail || `已全部标记检查通过 (${res.reviewed_count})`)
      await loadChanges({ silent: true })
    } catch (e) {
      onNotify('err', String(e))
    } finally {
      setReviewingAll(false)
    }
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

  const handleRollback = (rec: FileChangeRecord) => {
    setConfirmState({
      title: '确认回滚该次文件改动？',
      description: '将把文件恢复到本次 AI 修改前的快照状态；若文件之后还有人工修改，可能会被覆盖。',
      detail: rec.path,
      confirmLabel: '确认回滚',
      tone: 'warn',
      onConfirm: async () => {
        setRollingBackId(rec.id)
        try {
          const res = await backend.rollbackFileChange(rec.id)
          const updated = res.record
          setChanges((prev) => prev.map((c) => (c.id === updated.id ? { ...c, ...updated } : c)))
          const cached = changeDiffCacheRef.current.get(updated.id)
          if (cached) {
            changeDiffCacheRef.current.set(updated.id, { ...cached, ...updated })
          }
          setSelectedDiff((prev) => (prev && prev.id === updated.id ? { ...prev, ...updated } : prev))
          onNotify('ok', res.detail || `已回滚改动: ${rec.path}`)
          await loadChanges({ silent: true })
          onReload()
        } finally {
          setRollingBackId(null)
        }
      },
    })
  }

  const handleRestoreTrash = (item: TrashItem) => {
    setConfirmState({
      title: '确认从回收站还原文件？',
      description: '将把软删除的文件移回原始位置；若原路径已存在同名文件，可能会覆盖现有内容。',
      detail: item.original_path || item.trash_path,
      confirmLabel: '确认还原',
      tone: 'warn',
      onConfirm: async () => {
        setRestoringPath(item.trash_path)
        try {
          const res = await backend.restoreTrashItem(item.trash_path)
          onNotify('ok', `已还原文件至 ${res.original_path}`)
          await loadTrash({ silent: true })
          await loadChanges({ silent: true })
          onReload()
        } finally {
          setRestoringPath(null)
        }
      },
    })
  }

  const handleDeleteTrashItem = (item: TrashItem) => {
    setConfirmState({
      title: '确认彻底删除该回收站条目？',
      description: '将从本地回收站永久移除该条目及其还原元数据，删除后无法再通过回收站恢复。',
      detail: `${item.original_path || item.name} (${item.is_dir ? `文件夹 · ${formatBytes(item.size_bytes)}` : formatBytes(item.size_bytes)})`,
      confirmLabel: '彻底删除',
      tone: 'danger',
      onConfirm: async () => {
        setDeletingTrashPath(item.trash_path)
        try {
          const res = await backend.deleteTrashItem(item.trash_path)
          onNotify('ok', `已彻底删除回收站条目（释放 ${formatBytes(res.freed_bytes)}）`)
          await loadTrash({ silent: true })
          await loadChanges({ silent: true })
          onReload()
        } finally {
          setDeletingTrashPath(null)
        }
      },
    })
  }

  const handleEmptyTrash = () => {
    if (trashItems.length === 0 || emptyingTrash) return
    setConfirmState({
      title: '确认清空全部回收站？',
      description:
        '将永久删除工作区 .mcp_trash 与 .cache/trash 中的所有软删除文件、文件夹及还原元数据，此操作不可撤销。',
      detail: `共 ${trashItems.length} 项（工作区 ${trashStats.workspaceCount} 项 · 外部 ${trashStats.cacheCount} 项 · 占用 ${formatBytes(trashStats.totalBytes)}）`,
      confirmLabel: '确认清空',
      tone: 'danger',
      onConfirm: async () => {
        setEmptyingTrash(true)
        try {
          const res = await backend.emptyTrash()
          const skipHint = res.skipped_items > 0 ? `，跳过 ${res.skipped_items} 项占用中文件` : ''
          onNotify(
            'ok',
            `已清空回收站：移除 ${res.removed_items} 项，释放 ${formatBytes(res.freed_bytes)}${skipHint}`,
          )
          await loadTrash({ silent: true })
          await loadChanges({ silent: true })
          onReload()
        } finally {
          setEmptyingTrash(false)
        }
      },
    })
  }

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

  const activeStreamEvents = isViewingToday ? events : historicalEvents

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return activeStreamEvents.filter((e) => {
      if (moduleFilter !== 'all' && e.module !== moduleFilter) return false
      if (decisionFilter === 'ERROR') {
        const isErr = e.decision === 'ALLOW' && e.status !== 'OK' && e.status !== 'ROTATED'
        if (!isErr) return false
      } else if (decisionFilter !== 'all' && e.decision !== decisionFilter) {
        return false
      }
      if (!q) return true
      return (
        e.tool.toLowerCase().includes(q) ||
        e.module.toLowerCase().includes(q) ||
        e.status.toLowerCase().includes(q) ||
        e.message.toLowerCase().includes(q) ||
        JSON.stringify(e.args).toLowerCase().includes(q)
      )
    })
  }, [activeStreamEvents, query, moduleFilter, decisionFilter])

  const selectedDateMeta = useMemo(
    () => auditDates.find((d) => d.date === effectiveAuditDate) ?? null,
    [auditDates, effectiveAuditDate],
  )

  const handleRefreshCurrent = async () => {
    if (refreshing) return
    setRefreshing(true)
    try {
      onReload()
      if (subTab === 'changes') {
        await loadChanges({ forceRefreshDiff: true })
      } else if (subTab === 'trash') {
        await loadTrash()
      } else if (subTab === 'git') {
        await loadGitStatus(undefined, { forceRefreshDiff: true })
      } else {
        await loadAuditDates()
        if (!isViewingToday) {
          await loadAuditForDate(effectiveAuditDate)
        } else {
          await new Promise((r) => window.setTimeout(r, 220))
        }
      }
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <div className="flex min-h-full flex-col gap-3.5 pb-4">
      {/* Header + Sub-tabs */}
      <div id="tour-audit-tabs" className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 text-[18px] font-extrabold tracking-tight">实时审计与改动追踪</h1>
          <p className="m-0 mt-0.5 text-xs" style={{ color: 'var(--muted)' }}>
            实时监控工具调用、审查 AI 文件改动 Diff、检查通过/一键回滚、还原回收站及查看工作区 Git 变更
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="neko-modes">
            <button
              type="button"
              aria-pressed={subTab === 'stream'}
              onClick={() => setSubTab('stream')}
            >
              <Activity className="mr-1 inline h-3 w-3" /> 审计流水
            </button>
            <button
              type="button"
              aria-pressed={subTab === 'changes'}
              onClick={() => setSubTab('changes')}
              data-tooltip={
                pendingReviewCount > 0
                  ? `${pendingReviewCount} 条文件改动待检查（共 ${changes.length} 条）`
                  : `全部 ${changes.length} 条文件改动均已处理`
              }
            >
              <FileDiff className="mr-1 inline h-3 w-3" /> 文件改动
              {pendingReviewCount > 0 ? ` (${pendingReviewCount})` : ''}
            </button>
            <button
              type="button"
              aria-pressed={subTab === 'trash'}
              onClick={() => setSubTab('trash')}
            >
              <Trash2 className="mr-1 inline h-3 w-3" /> 回收站
              {trashItems.length > 0 ? ` (${trashItems.length})` : ''}
            </button>
            <button
              type="button"
              aria-pressed={subTab === 'git'}
              onClick={() => setSubTab('git')}
            >
              <GitBranch className="mr-1 inline h-3 w-3" /> Git 改动
            </button>
          </div>
          <button
            type="button"
            disabled={refreshing}
            onClick={handleRefreshCurrent}
            className="neko-btn neko-btn-soft"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />{' '}
            {refreshing ? '刷新中' : '刷新'}
          </button>
        </div>
      </div>

      {/* Sub-tab 1: Live Audit Stream (Daily Rotated Logs) */}
      {subTab === 'stream' && (
        <>
          <div className="neko-card flex flex-wrap items-center gap-2 py-2.5 px-3.5">
            <div className="relative flex-1 min-w-[180px]">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5"
                style={{ color: 'var(--muted)' }}
              />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索工具名、脱敏参数、违规说明..."
                className="neko-input neko-input-with-icon w-full"
              />
            </div>
            <NekoSelect<string>
              value={effectiveAuditDate}
              onChange={(val) => setSelectedAuditDate(val)}
              ariaLabel="按日期切换审计日志"
              icon={
                <Calendar
                  className="h-3.5 w-3.5"
                  style={{ color: isViewingToday ? 'var(--accent)' : 'var(--warn)' }}
                />
              }
              data-tooltip={
                selectedDateMeta
                  ? `日志文件: ${selectedDateMeta.filename} (${formatBytes(selectedDateMeta.size_bytes)})`
                  : '按日期切换本地审计日志文件'
              }
              style={{ minWidth: 184 }}
              options={
                auditDates.length === 0
                  ? [{ value: auditToday, label: `今天 (${auditToday})` }]
                  : auditDates.map((d) => {
                      const displayCount = d.is_today
                        ? Math.max(d.count, events.length)
                        : d.count
                      const label = d.is_today
                        ? `${d.date} (${displayCount})`
                        : d.is_legacy
                          ? `${d.filename} (${d.count})`
                          : `${d.date} (${d.count})`
                      return {
                        value: d.date,
                        label,
                        badge: d.is_today ? '今天' : d.is_legacy ? '历史归档' : undefined,
                      }
                    })
              }
            />
            <NekoSelect<string>
              value={moduleFilter}
              onChange={(val) => setModuleFilter(val)}
              ariaLabel="按模块筛选审计日志"
              style={{ minWidth: 124 }}
              options={[
                { value: 'all', label: '全部模块' },
                { value: 'filesystem', label: 'filesystem' },
                { value: 'terminal', label: 'terminal' },
                { value: 'gui', label: 'gui' },
                { value: 'browser', label: 'browser' },
                { value: 'system', label: 'system' },
                { value: 'security', label: 'security' },
              ]}
            />
            <div className="neko-modes">
              {['all', 'ALLOW', 'DENY', 'ERROR'].map((d) => (
                <button
                  key={d}
                  aria-pressed={decisionFilter === d}
                  onClick={() => setDecisionFilter(d)}
                >
                  {d === 'all' ? '全部' : d === 'ALLOW' ? '放行' : d === 'DENY' ? '拦截' : '异常'}
                </button>
              ))}
            </div>
          </div>

          {!isViewingToday && (
            <div
              className="neko-subbox flex flex-wrap items-center justify-between gap-2 px-3.5 py-2 text-xs"
              style={{ borderColor: 'var(--line-strong)' }}
            >
              <div className="flex flex-wrap items-center gap-2" style={{ color: 'var(--muted)' }}>
                <span
                  className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                  style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                >
                  历史日志只读
                </span>
                <span>
                  当前查看{' '}
                  <strong style={{ color: 'var(--ink)' }}>
                    {selectedDateMeta?.is_legacy
                      ? `历史归档 (${selectedDateMeta.filename})`
                      : effectiveAuditDate}
                  </strong>
                  {selectedDateMeta && !selectedDateMeta.is_legacy
                    ? ` · ${selectedDateMeta.filename} (${formatBytes(selectedDateMeta.size_bytes)})`
                    : ''}
                  ，实时推送已暂停混入
                </span>
              </div>
              <button
                type="button"
                onClick={() => setSelectedAuditDate(auditToday)}
                className="neko-btn neko-btn-soft py-1 px-2.5 text-[11px]"
              >
                返回今日实时流
              </button>
            </div>
          )}

          <div className="neko-card relative overflow-hidden p-0">
            {loadingAuditDate && <div className="neko-loading-bar" />}
            <div
              className="grid grid-cols-12 px-4 py-2.5 text-[11px] font-bold uppercase tracking-wider"
              style={{
                background: 'var(--surface-soft)',
                borderBottom: '1px solid var(--line)',
                color: 'var(--muted)',
              }}
            >
              <div className="col-span-2">本地时间</div>
              <div className="col-span-2">判定 / 状态</div>
              <div className="col-span-2">模块</div>
              <div className="col-span-3">工具</div>
              <div className="col-span-2">调用方</div>
              <div className="col-span-1 text-right">耗时</div>
            </div>

            <div className="max-h-[58vh] overflow-y-auto p-1.5 space-y-1">
              {loadingAuditDate && filtered.length === 0 ? (
                <div className="flex items-center justify-center gap-2 py-12 text-xs" style={{ color: 'var(--muted)' }}>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>正在加载 {effectiveAuditDate} 的审计日志...</span>
                </div>
              ) : filtered.length === 0 ? (
                <div className="py-12 text-center text-xs" style={{ color: 'var(--muted)' }}>
                  {isViewingToday ? '今日暂无匹配的审计记录' : `${effectiveAuditDate} 暂无匹配的审计记录`}
                </div>
              ) : (
                filtered.map((ev) => {
                  const expanded = expandedId === ev.id
                  const isDeny = ev.decision === 'DENY'
                  const isError = !isDeny && ev.status !== 'OK' && ev.status !== 'ROTATED'
                  return (
                    <div
                      key={ev.id}
                      className="rounded-xl overflow-hidden transition"
                      style={{
                        border: expanded
                          ? '1px solid var(--line-strong)'
                          : isDeny
                            ? '1px solid rgba(220, 53, 69, 0.24)'
                            : isError
                              ? '1px solid rgba(217, 119, 6, 0.28)'
                              : '1px solid transparent',
                        background: isDeny
                          ? 'var(--bad-soft)'
                          : isError
                            ? 'var(--warn-soft)'
                            : expanded
                              ? 'var(--accent-soft)'
                              : 'transparent',
                      }}
                    >
                      <button
                        onClick={() => setExpandedId(expanded ? null : ev.id)}
                        className="grid w-full grid-cols-12 items-center px-3 py-2 text-left text-xs transition hover:opacity-90"
                      >
                        <div
                          className="col-span-2 flex items-center gap-1.5 mono text-[11px]"
                          style={{ color: 'var(--muted)' }}
                          data-tooltip={formatLocalDateTime(ev.timestamp)}
                        >
                          {expanded ? (
                            <ChevronDown className="h-3 w-3 shrink-0" />
                          ) : (
                            <ChevronRight className="h-3 w-3 shrink-0" />
                          )}
                          {formatLocalTime(ev.timestamp)}
                        </div>
                        <div className="col-span-2 flex items-center gap-1.5 min-w-0">
                          <span
                            className="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-bold"
                            style={{
                              background: isDeny
                                ? 'var(--bad-soft)'
                                : isError
                                  ? 'var(--warn-soft)'
                                  : 'var(--good-soft)',
                              color: isDeny
                                ? 'var(--bad)'
                                : isError
                                  ? 'var(--warn)'
                                  : 'var(--good)',
                            }}
                          >
                            {isError ? 'ERROR' : ev.decision}
                          </span>
                          <span
                            className="truncate text-[11px]"
                            style={{
                              color: isDeny
                                ? 'var(--bad)'
                                : isError
                                  ? 'var(--warn)'
                                  : 'var(--muted)',
                              fontWeight: isDeny || isError ? 600 : 400,
                            }}
                            data-tooltip={ev.status}
                          >
                            {ev.status}
                          </span>
                        </div>
                        <div className="col-span-2 mono font-medium">{ev.module}</div>
                        <div
                          className="col-span-3 truncate mono font-semibold"
                          style={{ color: 'var(--accent)' }}
                        >
                          {ev.tool}
                        </div>
                        <div className="col-span-2 truncate" style={{ color: 'var(--muted)' }}>
                          {ev.client_id}
                        </div>
                        <div
                          className="col-span-1 text-right mono"
                          style={{ color: 'var(--muted)' }}
                        >
                          {ev.duration_ms.toFixed(0)}ms
                        </div>
                      </button>
                      {expanded && (
                        <div
                          className="px-6 py-3 text-xs space-y-2"
                          style={{
                            borderTop: '1px solid var(--line)',
                            background: 'var(--surface-soft)',
                          }}
                        >
                          <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                            完整时间:{' '}
                            <span className="mono">{formatLocalDateTime(ev.timestamp)}</span>
                          </div>
                          {ev.message && (
                            <div
                              style={{
                                color: isDeny
                                  ? 'var(--bad)'
                                  : isError
                                    ? 'var(--warn)'
                                    : 'var(--ink)',
                              }}
                            >
                              <span style={{ color: 'var(--muted)' }}>说明: </span>
                              {ev.message}
                            </div>
                          )}
                          <div>
                            <div className="mb-1 text-[11px]" style={{ color: 'var(--muted)' }}>
                              脱敏入参 (Sanitized Args):
                            </div>
                            <pre className="neko-subbox mono m-0 overflow-x-auto p-2.5 text-[11px]">
                              {JSON.stringify(ev.args, null, 2)}
                            </pre>
                          </div>
                        </div>
                      )}
                    </div>
                  )
                })
              )}
            </div>
          </div>
        </>
      )}

      {/* Sub-tab 2: AI File Changes + Diff + Approve + One-click Rollback */}
      {subTab === 'changes' && (
        <div className="grid grid-cols-1 items-start gap-3.5 lg:grid-cols-12">
          {/* Left: Change List */}
          <div className="neko-card relative overflow-hidden p-0 lg:sticky lg:top-0 lg:col-span-4">
            {loadingChanges && <div className="neko-loading-bar" />}
            <div
              className="space-y-2 px-3.5 py-2.5"
              style={{
                background: 'var(--surface-soft)',
                borderBottom: '1px solid var(--line)',
              }}
            >
              <div className="flex items-center justify-between gap-2 text-[11px] font-bold">
                <span style={{ color: 'var(--muted)' }}>
                  待检查 <span style={{ color: pendingReviewCount > 0 ? 'var(--accent)' : 'var(--good)' }}>{pendingReviewCount}</span> / 共 {changes.length}
                </span>
                {pendingReviewCount > 0 && (
                  <button
                    type="button"
                    disabled={reviewingAll}
                    onClick={handleReviewAll}
                    className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-bold transition hover:opacity-90"
                    style={{
                      background: 'var(--good-soft)',
                      color: 'var(--good)',
                      border: '1px solid rgba(14, 165, 122, 0.25)',
                    }}
                    data-tooltip="将所有未回滚的待检查改动一次性标记为已通过"
                  >
                    <CheckCheck className="h-3 w-3" />
                    {reviewingAll ? '处理中...' : '全部通过'}
                  </button>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-1">
                {(
                  [
                    ['all', '全部'],
                    ['pending', '待检查'],
                    ['reviewed', '已通过'],
                    ['rolled_back', '已回滚'],
                  ] as [ChangeFilter, string][]
                ).map(([key, label]) => {
                  const active = changeFilter === key
                  return (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setChangeFilter(key)}
                      className="rounded-full px-2 py-0.5 text-[10.5px] font-semibold transition"
                      style={{
                        background: active ? 'var(--accent-soft)' : 'transparent',
                        color: active ? 'var(--accent)' : 'var(--muted)',
                        border: active ? '1px solid var(--line-strong)' : '1px solid transparent',
                      }}
                    >
                      {label}
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="max-h-[56vh] overflow-y-auto p-2 space-y-1.5">
              {filteredChanges.length === 0 ? (
                <div className="px-4 py-12 text-center text-xs" style={{ color: 'var(--muted)' }}>
                  {changes.length === 0
                    ? '暂无通过 fs_* 记录的文件改动；执行写入、编辑、移动或删除后将自动记录快照与 Diff'
                    : '当前筛选条件下暂无记录'}
                </div>
              ) : (
                filteredChanges.map((rec) => {
                  const badge = actionBadge(rec.action)
                  const active = selectedChangeId === rec.id
                  const isReviewed = Boolean(rec.reviewed) && !rec.rolled_back
                  return (
                    <button
                      key={rec.id}
                      type="button"
                      onClick={() => setSelectedChangeId(rec.id)}
                      className="w-full rounded-xl px-3 py-2.5 text-left text-xs transition hover:opacity-95"
                      style={{
                        background: active ? 'var(--accent-soft)' : 'var(--surface-soft)',
                        border: active ? '1px solid var(--line-strong)' : '1px solid var(--line)',
                        opacity: isReviewed || rec.rolled_back ? 0.82 : 1,
                      }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5 min-w-0">
                          <span
                            className="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                            style={{ background: badge.bg, color: badge.color }}
                          >
                            {badge.label}
                          </span>
                          {isReviewed && (
                            <span
                              className="inline-flex shrink-0 items-center gap-0.5 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                            >
                              <CheckCircle2 className="h-2.5 w-2.5" /> 已通过
                            </span>
                          )}
                          {rec.rolled_back && (
                            <span
                              className="shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold"
                              style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                            >
                              已回滚
                            </span>
                          )}
                        </div>
                        <span
                          className="mono shrink-0 text-[10.5px]"
                          style={{ color: 'var(--muted)' }}
                          data-tooltip={formatLocalDateTime(rec.timestamp)}
                        >
                          {formatLocalTime(rec.timestamp)}
                        </span>
                      </div>
                      <div
                        className="mono mt-1 truncate font-semibold text-[11.5px]"
                        data-tooltip={rec.path}
                      >
                        {rec.path}
                      </div>
                      <div className="mt-1 flex items-center justify-between gap-2 text-[10.5px]">
                        <span className="truncate" style={{ color: 'var(--muted)' }}>
                          {rec.client_id} · {rec.tool}
                        </span>
                        {(rec.lines_added > 0 || rec.lines_removed > 0) && (
                          <span className="mono shrink-0 font-bold">
                            <span style={{ color: 'var(--good)' }}>+{rec.lines_added}</span>{' '}
                            <span style={{ color: 'var(--bad)' }}>-{rec.lines_removed}</span>
                          </span>
                        )}
                      </div>
                    </button>
                  )
                })
              )}
            </div>
          </div>

          {/* Right: Diff Viewer + Approve + Rollback (Zero-flicker with smooth loading animation) */}
          <div className="neko-card relative space-y-3 overflow-hidden lg:col-span-8">
            {loadingDiff && selectedDiff && <PanelLoadingOverlay label="正在刷新改动差异..." />}

            {!selectedDiff && loadingDiff ? (
              <DiffSkeleton label="正在加载文件改动 Diff..." />
            ) : !selectedDiff ? (
              <div className="py-16 text-center text-xs" style={{ color: 'var(--muted)' }}>
                在左侧选择一条文件改动以查看红删绿增 Diff、标记检查通过或一键回滚
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                        style={{
                          background: actionBadge(selectedDiff.action).bg,
                          color: actionBadge(selectedDiff.action).color,
                        }}
                      >
                        {actionBadge(selectedDiff.action).label}
                      </span>
                      <code className="mono text-xs font-bold break-all select-text">
                        {selectedDiff.path}
                      </code>
                      {Boolean(selectedDiff.reviewed) && !selectedDiff.rolled_back && (
                        <span
                          className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                          style={{ background: 'var(--good-soft)', color: 'var(--good)' }}
                          data-tooltip={
                            selectedDiff.reviewed_at
                              ? `通过时间: ${formatLocalDateTime(selectedDiff.reviewed_at)}`
                              : undefined
                          }
                        >
                          <CheckCircle2 className="h-3 w-3" /> 已检查通过
                        </span>
                      )}
                      {selectedDiff.rolled_back && (
                        <span
                          className="rounded-full px-2 py-0.5 text-[10.5px] font-bold"
                          style={{ background: 'var(--surface-soft)', color: 'var(--muted)' }}
                        >
                          已回滚
                        </span>
                      )}
                    </div>
                    <div className="text-[11px]" style={{ color: 'var(--muted)' }}>
                      {formatLocalDateTime(selectedDiff.timestamp)} · {selectedDiff.client_id} ·{' '}
                      {selectedDiff.summary}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {!selectedDiff.rolled_back && (
                      <button
                        type="button"
                        disabled={reviewingId === selectedDiff.id}
                        onClick={() => handleReviewChange(selectedDiff, !selectedDiff.reviewed)}
                        className={`neko-btn text-xs ${
                          selectedDiff.reviewed ? 'neko-btn-soft' : 'neko-btn-primary'
                        }`}
                        style={
                          selectedDiff.reviewed
                            ? {
                                color: 'var(--good)',
                                borderColor: 'rgba(14, 165, 122, 0.35)',
                              }
                            : undefined
                        }
                        data-tooltip={
                          selectedDiff.reviewed
                            ? '点击可取消已通过标记，重新放回待检查列表'
                            : '确认此文件改动无误并标记为检查通过'
                        }
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        {reviewingId === selectedDiff.id
                          ? '处理中...'
                          : selectedDiff.reviewed
                            ? '取消通过'
                            : '检查通过'}
                      </button>
                    )}

                    <button
                      type="button"
                      disabled={!selectedDiff.can_rollback || rollingBackId === selectedDiff.id}
                      onClick={() => handleRollback(selectedDiff)}
                      className="neko-btn neko-btn-soft shrink-0 text-xs"
                      style={{
                        color: selectedDiff.can_rollback ? 'var(--warn)' : 'var(--muted)',
                      }}
                      data-tooltip={
                        selectedDiff.rolled_back
                          ? '该改动已回滚'
                          : selectedDiff.can_rollback
                            ? '将文件恢复至本次 AI 操作前的快照状态'
                            : '该记录无可用回滚快照'
                      }
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      {rollingBackId === selectedDiff.id
                        ? '回滚中...'
                        : selectedDiff.rolled_back
                          ? '已回滚'
                          : '一键回滚'}
                    </button>
                  </div>
                </div>

                <DiffViewer
                  lines={selectedDiff.lines}
                  images={selectedDiff.images}
                  truncated={selectedDiff.truncated}
                  note={selectedDiff.note}
                  maxHeightClass="max-h-[50vh]"
                />
              </>
            )}
          </div>
        </div>
      )}

      {/* Sub-tab 3: Soft-Deleted Trash Restore & Empty */}
      {subTab === 'trash' && (
        <div className="flex flex-1 flex-col gap-3">
          {/* Top Filter, Storage Stats & Empty Trash Toolbar */}
          <div className="neko-card flex flex-wrap items-center justify-between gap-2.5 py-2.5 px-3.5 text-xs">
            <div className="flex flex-1 flex-wrap items-center gap-2 min-w-[220px]">
              <div className="relative flex-1 min-w-[180px] max-w-[340px]">
                <Search
                  className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5"
                  style={{ color: 'var(--muted)' }}
                />
                <input
                  value={trashQuery}
                  onChange={(e) => setTrashQuery(e.target.value)}
                  placeholder="搜索原路径、文件名或来源..."
                  className="neko-input neko-input-with-icon w-full"
                />
              </div>

              <div className="neko-modes shrink-0">
                {(
                  [
                    ['all', `全部 (${trashItems.length})`],
                    ['workspace', `工作区 (${trashStats.workspaceCount})`],
                    ['cache', `外部 (${trashStats.cacheCount})`],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={trashSourceFilter === key}
                    onClick={() => setTrashSourceFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <span
                className="mono inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold"
                style={{
                  background: 'var(--surface-soft)',
                  border: '1px solid var(--line)',
                  color: 'var(--muted)',
                }}
                data-tooltip="工作区 .mcp_trash 与 .cache/trash 合计占用空间"
              >
                <HardDrive className="h-3 w-3" style={{ color: 'var(--accent)' }} />
                占用 {formatBytes(trashStats.totalBytes)}
              </span>

              <button
                type="button"
                disabled={trashItems.length === 0 || emptyingTrash}
                onClick={handleEmptyTrash}
                className="neko-btn neko-btn-soft py-1.5 px-3 text-xs"
                style={
                  trashItems.length > 0
                    ? {
                        color: 'var(--bad)',
                        borderColor: 'rgba(220, 53, 69, 0.32)',
                        background: 'var(--bad-soft)',
                      }
                    : undefined
                }
                data-tooltip={
                  trashItems.length === 0
                    ? '当前回收站为空'
                    : '永久删除所有受控回收站中的文件与还原元数据'
                }
              >
                <Trash2 className="h-3.5 w-3.5" />
                {emptyingTrash ? '清空中...' : '清空回收站'}
              </button>
            </div>
          </div>

          {/* Full-Height Trash Items Card */}
          <div className="neko-card relative flex flex-1 flex-col overflow-hidden p-0 min-h-[380px]">
            {loadingTrash && <div className="neko-loading-bar" />}
            <div
              className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-[11px] font-bold"
              style={{
                background: 'var(--surface-soft)',
                borderBottom: '1px solid var(--line)',
                color: 'var(--muted)',
              }}
            >
              <span>受控回收站条目（工作区 .mcp_trash 与 .cache/trash）</span>
              <span>
                {loadingTrash
                  ? '扫描中...'
                  : filteredTrashItems.length === trashItems.length
                    ? `共 ${trashItems.length} 项 · ${formatBytes(trashStats.totalBytes)}`
                    : `显示 ${filteredTrashItems.length} / ${trashItems.length} 项`}
              </span>
            </div>

            <div className="flex flex-1 flex-col overflow-y-auto p-3">
              {trashItems.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-5 px-4 py-8 text-center">
                  <div
                    className="flex h-12 w-12 items-center justify-center rounded-2xl"
                    style={{
                      background: 'var(--good-soft)',
                      color: 'var(--good)',
                      border: '1px solid rgba(14, 165, 122, 0.24)',
                    }}
                  >
                    <ShieldCheck className="h-6 w-6" />
                  </div>
                  <div className="max-w-md space-y-1">
                    <div className="text-[14px] font-bold">回收站干净整洁，暂无待处理条目</div>
                    <p className="m-0 text-xs leading-relaxed" style={{ color: 'var(--muted)' }}>
                      AI 通过 <code className="mono font-semibold">fs_delete_file</code> 删除的文件与文件夹默认会先移入受控回收站，确认无误后再清理，避免误删丢失。
                    </p>
                  </div>
                  <div className="grid w-full max-w-2xl grid-cols-1 gap-2.5 text-left sm:grid-cols-3">
                    <div className="neko-subbox p-3 space-y-1">
                      <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                        <Folder className="h-3.5 w-3.5" style={{ color: 'var(--accent)' }} />
                        工作区回收站
                      </div>
                      <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                        工作区内的删除条目暂存在 <code className="mono">.mcp_trash</code>，随时可还原至原目录。
                      </div>
                    </div>
                    <div className="neko-subbox p-3 space-y-1">
                      <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                        <HardDrive className="h-3.5 w-3.5" style={{ color: 'var(--accent-2)' }} />
                        外部统一回收站
                      </div>
                      <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                        Turbo 外部路径删除统一收纳至 <code className="mono">.cache/trash</code> 并附带原路径元数据。
                      </div>
                    </div>
                    <div className="neko-subbox p-3 space-y-1">
                      <div className="flex items-center gap-1.5 text-[11.5px] font-bold">
                        <RotateCcw className="h-3.5 w-3.5" style={{ color: 'var(--good)' }} />
                        可还原可清空
                      </div>
                      <div className="text-[11px] leading-relaxed" style={{ color: 'var(--muted)' }}>
                        支持单条一键还原、单项彻底删除或一键清空全部，所有操作均记入审计流水。
                      </div>
                    </div>
                  </div>
                </div>
              ) : filteredTrashItems.length === 0 ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-2.5 py-12 text-center text-xs">
                  <span style={{ color: 'var(--muted)' }}>当前筛选条件下没有匹配的回收站条目</span>
                  <button
                    type="button"
                    onClick={() => {
                      setTrashQuery('')
                      setTrashSourceFilter('all')
                    }}
                    className="neko-btn neko-btn-soft py-1 px-3 text-xs"
                  >
                    重置筛选
                  </button>
                </div>
              ) : (
                <div className="space-y-2">
                  {filteredTrashItems.map((item) => {
                    const isRestoring = restoringPath === item.trash_path
                    const isDeleting = deletingTrashPath === item.trash_path
                    const rowBusy = isRestoring || isDeleting || emptyingTrash
                    return (
                      <div
                        key={item.trash_path}
                        className="flex flex-wrap items-center justify-between gap-3 rounded-xl px-3.5 py-3 text-xs transition"
                        style={{
                          background: 'var(--surface-soft)',
                          border: '1px solid var(--line)',
                        }}
                      >
                        <div className="flex min-w-0 flex-1 items-start gap-2.5">
                          <div
                            className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl"
                            style={{
                              background: item.is_dir ? 'var(--warn-soft)' : 'var(--accent-soft)',
                              color: item.is_dir ? 'var(--warn)' : 'var(--accent)',
                            }}
                          >
                            {item.is_dir ? (
                              <Folder className="h-4 w-4" />
                            ) : (
                              <FileText className="h-4 w-4" />
                            )}
                          </div>
                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <span
                                className="rounded-full px-2 py-0.5 text-[10px] font-bold shrink-0"
                                style={{
                                  background:
                                    item.source === 'cache_trash'
                                      ? 'var(--warn-soft)'
                                      : 'var(--accent-soft)',
                                  color:
                                    item.source === 'cache_trash'
                                      ? 'var(--warn)'
                                      : 'var(--accent)',
                                }}
                              >
                                {item.source === 'cache_trash' ? '外部回收站' : item.source}
                              </span>
                              <span
                                className="mono font-bold truncate select-text"
                                data-tooltip={item.original_path || item.name}
                              >
                                {item.original_path || item.name}
                              </span>
                            </div>
                            <div
                              className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px]"
                              style={{ color: 'var(--muted)' }}
                            >
                              <span>删除时间: {formatLocalDateTime(item.deleted_at)}</span>
                              <span>
                                类型/大小:{' '}
                                {item.is_dir
                                  ? `文件夹 (${formatBytes(item.size_bytes)})`
                                  : formatBytes(item.size_bytes)}
                              </span>
                              <span
                                className="mono truncate max-w-[340px]"
                                data-tooltip={item.trash_path}
                              >
                                暂存: {item.name}
                              </span>
                            </div>
                          </div>
                        </div>

                        <div className="flex items-center gap-2 shrink-0">
                          <button
                            type="button"
                            disabled={!item.can_restore || rowBusy}
                            onClick={() => handleRestoreTrash(item)}
                            className="neko-btn neko-btn-primary py-1.5 px-3 text-xs"
                          >
                            <RotateCcw className="h-3.5 w-3.5" />
                            {isRestoring ? '还原中...' : '一键还原'}
                          </button>
                          <button
                            type="button"
                            disabled={rowBusy}
                            onClick={() => handleDeleteTrashItem(item)}
                            className="neko-btn neko-btn-soft py-1.5 px-2.5 text-xs"
                            style={{ color: 'var(--bad)' }}
                            data-tooltip="从回收站永久删除该条目"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            {isDeleting ? '删除中...' : '彻底删除'}
                          </button>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>

            {/* Grounded Protection & Storage Footer */}
            <div
              className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-[11px]"
              style={{
                background: 'var(--surface-soft)',
                borderTop: '1px solid var(--line)',
                color: 'var(--muted)',
              }}
            >
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold"
                  style={{
                    background:
                      config?.modules?.filesystem?.soft_delete !== false
                        ? 'var(--good-soft)'
                        : 'var(--warn-soft)',
                    color:
                      config?.modules?.filesystem?.soft_delete !== false
                        ? 'var(--good)'
                        : 'var(--warn)',
                  }}
                >
                  <ShieldCheck className="h-3 w-3" />
                  {config?.modules?.filesystem?.soft_delete !== false
                    ? '软删除保护已开启'
                    : '软删除保护已关闭'}
                </span>
                <span>
                  工作区 {trashStats.workspaceCount} 项 · 外部 {trashStats.cacheCount} 项
                  {trashStats.dirCount > 0 ? ` · 含 ${trashStats.dirCount} 个文件夹` : ''}
                </span>
              </div>
              <span>还原或清空操作均会自动写入本地审计流水</span>
            </div>
          </div>
        </div>
      )}

      {/* Sub-tab 4: Workspace Git Diff & Commit History */}
      {subTab === 'git' && (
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
              const isWorkingClean = Boolean(gitStatus && gitStatus.files.length === 0)
              return (
                <div
                  className={`grid flex-1 grid-cols-1 gap-3.5 lg:grid-cols-12 ${
                    isWorkingClean ? 'items-stretch' : 'items-start'
                  }`}
                >
                  <div
                    className={`neko-card relative flex flex-col overflow-hidden p-0 lg:col-span-4 ${
                      isWorkingClean ? 'min-h-[380px]' : 'lg:sticky lg:top-0'
                    }`}
                  >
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
                        isWorkingClean
                          ? 'flex flex-1 flex-col items-center justify-center gap-3 px-5 py-10 text-center'
                          : 'max-h-[54vh] overflow-y-auto'
                      }
                    >
                      {!gitStatus || gitStatus.files.length === 0 ? (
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
                    className={`neko-card relative flex flex-col overflow-hidden lg:col-span-8 ${
                      isWorkingClean ? 'min-h-[380px] space-y-4' : 'space-y-2.5'
                    }`}
                  >
                    {loadingGitDiff && gitFileDiff && <PanelLoadingOverlay label="正在刷新 Git Diff..." />}
                    {selectedGitFile ? (
                      <>
                        <div className="flex items-center justify-between gap-2 text-xs">
                          <code className="mono font-bold break-all select-text">{selectedGitFile}</code>
                          <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
                            工作区对比 HEAD
                          </span>
                        </div>
                        {loadingGitDiff && !gitFileDiff ? (
                          <DiffSkeleton label="正在读取 Git Diff..." />
                        ) : (
                          <DiffViewer
                            lines={gitFileDiff?.lines ?? []}
                            images={gitFileDiff?.images}
                            truncated={gitFileDiff?.truncated}
                            note={gitFileDiff?.note}
                            maxHeightClass="max-h-[48vh]"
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
            <div className="grid grid-cols-1 items-start gap-3.5 lg:grid-cols-12">
              <div className="neko-card relative overflow-hidden p-0 lg:sticky lg:top-0 lg:col-span-4">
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
                <div className="max-h-[54vh] overflow-y-auto p-2 space-y-1.5">
                  {gitCommits.length === 0 ? (
                    <div className="px-4 py-12 text-center text-xs" style={{ color: 'var(--muted)' }}>
                      {loadingGit ? '正在加载提交历史...' : '暂无本地提交记录'}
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

              <div className="neko-card relative space-y-3 overflow-hidden lg:col-span-8">
                {loadingCommitFiles && commitFilesResult && (
                  <PanelLoadingOverlay label="正在加载提交文件列表..." />
                )}
                {(() => {
                  const activeCommit = gitCommits.find((c) => c.hash === selectedCommitHash)
                  if (!activeCommit) {
                    return (
                      <div className="py-16 text-center text-xs" style={{ color: 'var(--muted)' }}>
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
                        <DiffSkeleton label="正在读取提交改动文件清单..." />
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
      )}

      <ConfirmModal
        state={confirmState}
        busy={confirmBusy}
        onCancel={() => setConfirmState(null)}
        onConfirm={executeConfirm}
      />
    </div>
  )
}
