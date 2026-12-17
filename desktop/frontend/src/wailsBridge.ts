import type {
  AppChangelog,
  AppConfig,
  AuditDatesResponse,
  AuditEvent,
  CacheCleanResult,
  CacheStats,
  DesktopSettings,
  DeviceTrustState,
  DiscoveredWindow,
  EngineState,
  FileChangeDiff,
  FileChangeRecord,
  GitCommitFilesResult,
  GitCommitSummary,
  GitDiffResult,
  GitRepoChanges,
  HealthSnapshot,
  OAuthState,
  ReviewAllResult,
  ReviewResult,
  RollbackResult,
  TrashDeleteResult,
  TrashEmptyResult,
  TrashItem,
  TrashRestoreResult,
  TunnelDiscoveryResult,
  TunnelStatus,
  QuotaSnapshot,
  WebQuotaBrowserAuthResult,
  WebQuotaCredentialStatus,
  VisionBridgeSettings,
  VisionBridgeUpdate,
  VisionModelsResult,
  VisionTestResult,
  WebQuotaCredentialsUpdate,
  UpdatePreferences,
  UpdateState,
  RuntimeEnvStatus,
  BootstrapOptions,
  BootstrapState,
  AutomationTasksResponse,
  AgentTaskTrace,
  WorkflowTask,
  GameAddonActionResult,
  GameAddonsStatus,
} from './types'

interface WailsAppBinding {
  WindowMinimize(): Promise<void>
  WindowToggleMaximize(): Promise<boolean>
  WindowIsMaximised(): Promise<boolean>
  WindowClose(): Promise<void>
  GetDesktopSettings(): Promise<DesktopSettings>
  SaveDesktopSettings(
    closeAction: string,
    startMinimized: boolean,
    autoStart: boolean,
    runAsAdmin: boolean,
  ): Promise<DesktopSettings>
  RelaunchAsAdmin(): Promise<void>
  SetUITheme(theme: string): Promise<void>
  OpenCacheFolder(): Promise<void>
  OpenConfigFolder(): Promise<void>
  GetCacheStats(): Promise<CacheStats>
  ClearCache(scope: string): Promise<CacheCleanResult>
  GetConfig(): Promise<AppConfig>
  GetConfigPath(): Promise<string>
  SaveConfigAndRestart(cfg: AppConfig): Promise<void>
  RotatePrimaryToken(): Promise<string>
  PickWorkspaceDirectory(): Promise<string>
  PickExecutableFile(): Promise<string>
  GetEngineState(): Promise<EngineState>
  GetEngineLogs(): Promise<string[]>
  StartEngine(): Promise<void>
  StopEngine(): Promise<void>
  RestartEngine(): Promise<void>
  GetHealth(): Promise<HealthSnapshot>
  TriggerPanic(reason: string): Promise<void>
  ResumeFromPanic(): Promise<void>
  GetRecentAudit(limit: number, module: string, decision: string): Promise<AuditEvent[]>
  GetAuditDates(): Promise<AuditDatesResponse>
  GetAuditByDate(
    date: string,
    limit: number,
    module: string,
    decision: string,
  ): Promise<AuditEvent[]>
  GetRecentFileChanges(limit: number): Promise<FileChangeRecord[]>
  GetFileChangeDiff(changeID: string): Promise<FileChangeDiff>
  RollbackFileChange(changeID: string): Promise<RollbackResult>
  ReviewFileChange(changeID: string, reviewed: boolean): Promise<ReviewResult>
  ReviewAllFileChanges(): Promise<ReviewAllResult>
  ListTrashItems(): Promise<TrashItem[]>
  RestoreTrashItem(trashPath: string): Promise<TrashRestoreResult>
  DeleteTrashItem(trashPath: string): Promise<TrashDeleteResult>
  EmptyTrash(): Promise<TrashEmptyResult>
  GetRepoRoot(): Promise<string>
  GetWorkspaceGitChanges(dirPath: string): Promise<GitRepoChanges>
  GetWorkspaceGitFileDiff(dirPath: string, filePath: string): Promise<GitDiffResult>
  GetWorkspaceGitCommits(dirPath: string, limit: number): Promise<GitCommitSummary[]>
  GetWorkspaceGitCommitDiff(dirPath: string, commitHash: string): Promise<GitDiffResult>
  GetWorkspaceGitCommitFiles(dirPath: string, commitHash: string): Promise<GitCommitFilesResult>
  GetWorkspaceGitCommitFileDiff(
    dirPath: string,
    commitHash: string,
    filePath: string,
    oldPath: string,
  ): Promise<GitDiffResult>
  GetAppChangelog(limit: number): Promise<AppChangelog>
  GetCommitDiff(commitHash: string): Promise<GitDiffResult>
  DiscoverWindows(): Promise<DiscoveredWindow[]>
  GetOAuthState(): Promise<OAuthState>
  RevokeOAuthSession(tokenID: string): Promise<void>
  RotateOAuthPasscode(): Promise<string>
  GetDeviceTrustState(): Promise<DeviceTrustState>
  ApproveDevice(approvalID: string): Promise<DeviceTrustState>
  DenyDevice(approvalID: string): Promise<DeviceTrustState>
  RemoveTrustedDevice(deviceKey: string): Promise<DeviceTrustState>
  RenameTrustedDevice(deviceKey: string, alias: string): Promise<DeviceTrustState>
  StartTunnel(): Promise<void>
  StopTunnel(): Promise<void>
  GetTunnelStatus(): Promise<TunnelStatus>
  ClearTunnelLogs(): Promise<TunnelStatus>
  DiscoverExternalTunnels(): Promise<TunnelDiscoveryResult>
  OpenExternalURL(rawURL: string): Promise<void>
  GetConnectionSnippets(): Promise<Record<string, string>>
  GetWebQuota(force: boolean): Promise<QuotaSnapshot>
  GetWebQuotaCredentialStatus(): Promise<WebQuotaCredentialStatus>
  SaveWebQuotaCredentials(upd: WebQuotaCredentialsUpdate): Promise<WebQuotaCredentialStatus>
  ClearWebQuotaCredentials(provider: string): Promise<WebQuotaCredentialStatus>
  StartWebQuotaBrowserAuth(provider: string): Promise<WebQuotaBrowserAuthResult>
  CancelWebQuotaBrowserAuth(): Promise<void>
  GetVisionBridgeSettings(): Promise<VisionBridgeSettings>
  SaveVisionBridgeSettings(upd: VisionBridgeUpdate): Promise<VisionBridgeSettings>
  ClearVisionBridgeSettings(): Promise<VisionBridgeSettings>
  TestVisionBridge(upd: VisionBridgeUpdate): Promise<VisionTestResult>
  ListVisionBridgeModels(upd: VisionBridgeUpdate): Promise<VisionModelsResult>
  GetUpdateState(): Promise<UpdateState>
  GetUpdatePreferences(): Promise<UpdatePreferences>
  SaveUpdatePreferences(prefs: UpdatePreferences): Promise<UpdatePreferences>
  CheckForUpdates(manual: boolean): Promise<UpdateState>
  DownloadUpdate(): Promise<UpdateState>
  CancelUpdateDownload(): Promise<UpdateState>
  IgnoreUpdateVersion(version: string): Promise<UpdateState>
  InstallUpdateAndRestart(): Promise<void>
  GetRuntimeEnvStatus(): Promise<RuntimeEnvStatus>
  GetBootstrapState(): Promise<BootstrapState>
  StartEnvBootstrap(opts: BootstrapOptions): Promise<BootstrapState>
  CancelEnvBootstrap(): Promise<BootstrapState>
  GetAutomationTasks(status: string, limit: number): Promise<AutomationTasksResponse>
  GetAutomationTaskDetail(taskID: string, includeEvents: boolean): Promise<WorkflowTask>
  CancelAutomationTask(taskID: string, reason: string): Promise<WorkflowTask>
  ResumeAutomationTask(taskID: string, confirmIrreversible: boolean): Promise<WorkflowTask>
  RunAutomationWorkflow(workflowID: string, params: Record<string, unknown>): Promise<WorkflowTask>
  GetAutomationTaskTrace(taskID: string, limit: number, phase: string): Promise<AgentTaskTrace>
  ConfirmAutomationAction(
    taskID: string,
    stepID: string,
    approve: boolean,
    reason: string,
  ): Promise<WorkflowTask>
  GetGameAddonsStatus(): Promise<GameAddonsStatus>
  InstallGameAddon(
    addonID: string,
    enableAfter: boolean,
    useChinaMirror: boolean,
  ): Promise<GameAddonActionResult>
  ToggleGameAddon(addonID: string, enabled: boolean): Promise<GameAddonActionResult>
  CancelGameAddon(addonID: string): Promise<GameAddonActionResult>
}

interface WailsRuntime {
  EventsOn(eventName: string, callback: (...data: unknown[]) => void): () => void
  EventsOff(eventName: string): void
}

declare global {
  interface Window {
    go?: {
      main?: {
        App?: WailsAppBinding
      }
    }
    runtime?: WailsRuntime
  }
}

function getApp(): WailsAppBinding {
  const binding = window.go?.main?.App
  if (!binding) {
    throw new Error('Wails runtime is not available (run inside NekoPilot desktop app).')
  }
  return binding
}

export const backend = {
  isAvailable: () => Boolean(window.go?.main?.App),
  windowMinimize: () => getApp().WindowMinimize(),
  windowToggleMaximize: () => getApp().WindowToggleMaximize(),
  windowIsMaximised: () => getApp().WindowIsMaximised(),
  windowClose: () => getApp().WindowClose(),
  getDesktopSettings: () => getApp().GetDesktopSettings(),
  saveDesktopSettings: (
    closeAction: string,
    startMinimized: boolean,
    autoStart: boolean,
    runAsAdmin: boolean,
  ) => getApp().SaveDesktopSettings(closeAction, startMinimized, autoStart, runAsAdmin),
  relaunchAsAdmin: () => getApp().RelaunchAsAdmin(),
  setUITheme: (theme: 'light' | 'dark') => getApp().SetUITheme(theme),
  openCacheFolder: () => getApp().OpenCacheFolder(),
  openConfigFolder: () => getApp().OpenConfigFolder(),
  getCacheStats: () => getApp().GetCacheStats(),
  clearCache: (scope = 'all') => getApp().ClearCache(scope),
  getConfig: () => getApp().GetConfig(),
  getConfigPath: () => getApp().GetConfigPath(),
  saveConfigAndRestart: (cfg: AppConfig) => getApp().SaveConfigAndRestart(cfg),
  rotatePrimaryToken: () => getApp().RotatePrimaryToken(),
  pickWorkspaceDirectory: () => getApp().PickWorkspaceDirectory(),
  pickExecutableFile: () => getApp().PickExecutableFile(),
  getEngineState: () => getApp().GetEngineState(),
  getEngineLogs: () => getApp().GetEngineLogs(),
  startEngine: () => getApp().StartEngine(),
  stopEngine: () => getApp().StopEngine(),
  restartEngine: () => getApp().RestartEngine(),
  getHealth: () => getApp().GetHealth(),
  triggerPanic: (reason: string) => getApp().TriggerPanic(reason),
  resumeFromPanic: () => getApp().ResumeFromPanic(),
  getRecentAudit: (limit = 150, module = '', decision = '') =>
    getApp().GetRecentAudit(limit, module, decision),
  getAuditDates: () => getApp().GetAuditDates(),
  getAuditByDate: (date: string, limit = 500, module = '', decision = '') =>
    getApp().GetAuditByDate(date, limit, module, decision),
  getRecentFileChanges: (limit = 100) => getApp().GetRecentFileChanges(limit),
  getFileChangeDiff: (changeID: string) => getApp().GetFileChangeDiff(changeID),
  rollbackFileChange: (changeID: string) => getApp().RollbackFileChange(changeID),
  reviewFileChange: (changeID: string, reviewed = true) =>
    getApp().ReviewFileChange(changeID, reviewed),
  reviewAllFileChanges: () => getApp().ReviewAllFileChanges(),
  listTrashItems: () => getApp().ListTrashItems(),
  restoreTrashItem: (trashPath: string) => getApp().RestoreTrashItem(trashPath),
  deleteTrashItem: (trashPath: string) => getApp().DeleteTrashItem(trashPath),
  emptyTrash: () => getApp().EmptyTrash(),
  getRepoRoot: () => getApp().GetRepoRoot(),
  getWorkspaceGitChanges: (dirPath = '') => getApp().GetWorkspaceGitChanges(dirPath),
  getWorkspaceGitFileDiff: (dirPath: string, filePath: string) =>
    getApp().GetWorkspaceGitFileDiff(dirPath, filePath),
  getWorkspaceGitCommits: (dirPath = '', limit = 40) =>
    getApp().GetWorkspaceGitCommits(dirPath, limit),
  getWorkspaceGitCommitDiff: (dirPath: string, commitHash: string) =>
    getApp().GetWorkspaceGitCommitDiff(dirPath, commitHash),
  getWorkspaceGitCommitFiles: (dirPath: string, commitHash: string) =>
    getApp().GetWorkspaceGitCommitFiles(dirPath, commitHash),
  getWorkspaceGitCommitFileDiff: (
    dirPath: string,
    commitHash: string,
    filePath: string,
    oldPath = '',
  ) => getApp().GetWorkspaceGitCommitFileDiff(dirPath, commitHash, filePath, oldPath),
  getAppChangelog: (limit = 25) => getApp().GetAppChangelog(limit),
  getCommitDiff: (commitHash: string) => getApp().GetCommitDiff(commitHash),
  discoverWindows: () => getApp().DiscoverWindows(),
  getOAuthState: () => getApp().GetOAuthState(),
  revokeOAuthSession: (tokenID: string) => getApp().RevokeOAuthSession(tokenID),
  rotateOAuthPasscode: () => getApp().RotateOAuthPasscode(),
  getDeviceTrustState: () => getApp().GetDeviceTrustState(),
  approveDevice: (approvalID: string) => getApp().ApproveDevice(approvalID),
  denyDevice: (approvalID: string) => getApp().DenyDevice(approvalID),
  removeTrustedDevice: (deviceKey: string) => getApp().RemoveTrustedDevice(deviceKey),
  renameTrustedDevice: (deviceKey: string, alias: string) =>
    getApp().RenameTrustedDevice(deviceKey, alias),
  startTunnel: () => getApp().StartTunnel(),
  stopTunnel: () => getApp().StopTunnel(),
  getTunnelStatus: () => getApp().GetTunnelStatus(),
  clearTunnelLogs: () => getApp().ClearTunnelLogs(),
  discoverExternalTunnels: () => getApp().DiscoverExternalTunnels(),
  openExternalURL: (rawURL: string) => getApp().OpenExternalURL(rawURL),
  getConnectionSnippets: () => getApp().GetConnectionSnippets(),
  getWebQuota: (force = false) => getApp().GetWebQuota(force),
  getWebQuotaCredentialStatus: () => getApp().GetWebQuotaCredentialStatus(),
  saveWebQuotaCredentials: (upd: WebQuotaCredentialsUpdate) =>
    getApp().SaveWebQuotaCredentials(upd),
  clearWebQuotaCredentials: (provider: string) => getApp().ClearWebQuotaCredentials(provider),
  startWebQuotaBrowserAuth: (provider: string) => getApp().StartWebQuotaBrowserAuth(provider),
  cancelWebQuotaBrowserAuth: () => getApp().CancelWebQuotaBrowserAuth(),
  getVisionBridgeSettings: () => getApp().GetVisionBridgeSettings(),
  saveVisionBridgeSettings: (upd: VisionBridgeUpdate) => getApp().SaveVisionBridgeSettings(upd),
  clearVisionBridgeSettings: () => getApp().ClearVisionBridgeSettings(),
  testVisionBridge: (upd: VisionBridgeUpdate) => getApp().TestVisionBridge(upd),
  listVisionBridgeModels: (upd: VisionBridgeUpdate) => getApp().ListVisionBridgeModels(upd),
  getUpdateState: () => getApp().GetUpdateState(),
  getUpdatePreferences: () => getApp().GetUpdatePreferences(),
  saveUpdatePreferences: (prefs: UpdatePreferences) => getApp().SaveUpdatePreferences(prefs),
  checkForUpdates: (manual = true) => getApp().CheckForUpdates(manual),
  downloadUpdate: () => getApp().DownloadUpdate(),
  cancelUpdateDownload: () => getApp().CancelUpdateDownload(),
  ignoreUpdateVersion: (version: string) => getApp().IgnoreUpdateVersion(version),
  installUpdateAndRestart: () => getApp().InstallUpdateAndRestart(),
  getRuntimeEnvStatus: () => getApp().GetRuntimeEnvStatus(),
  getBootstrapState: () => getApp().GetBootstrapState(),
  startEnvBootstrap: (opts: BootstrapOptions) => getApp().StartEnvBootstrap(opts),
  cancelEnvBootstrap: () => getApp().CancelEnvBootstrap(),
  getAutomationTasks: (status = '', limit = 50) => getApp().GetAutomationTasks(status, limit),
  getAutomationTaskDetail: (taskID: string, includeEvents = true) =>
    getApp().GetAutomationTaskDetail(taskID, includeEvents),
  cancelAutomationTask: (taskID: string, reason = 'Cancelled from Desktop') =>
    getApp().CancelAutomationTask(taskID, reason),
  resumeAutomationTask: (taskID: string, confirmIrreversible = false) =>
    getApp().ResumeAutomationTask(taskID, confirmIrreversible),
  runAutomationWorkflow: (workflowID: string, params: Record<string, unknown> = {}) =>
    getApp().RunAutomationWorkflow(workflowID, params),
  getAutomationTaskTrace: (taskID: string, limit = 100, phase = '') =>
    getApp().GetAutomationTaskTrace(taskID, limit, phase),
  confirmAutomationAction: (
    taskID: string,
    stepID = '',
    approve = true,
    reason = '',
  ) => getApp().ConfirmAutomationAction(taskID, stepID, approve, reason),
  getGameAddonsStatus: () => getApp().GetGameAddonsStatus(),
  installGameAddon: (addonID: string, enableAfter = true, useChinaMirror = true) =>
    getApp().InstallGameAddon(addonID, enableAfter, useChinaMirror),
  toggleGameAddon: (addonID: string, enabled: boolean) =>
    getApp().ToggleGameAddon(addonID, enabled),
  cancelGameAddon: (addonID: string) => getApp().CancelGameAddon(addonID),
  onEvent: (eventName: string, handler: (...args: unknown[]) => void): (() => void) => {
    if (window.runtime?.EventsOn) {
      return window.runtime.EventsOn(eventName, handler)
    }
    return () => {}
  },
}
