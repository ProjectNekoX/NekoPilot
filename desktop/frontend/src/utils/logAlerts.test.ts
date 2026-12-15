import test from 'node:test'
import assert from 'node:assert/strict'
import {
  classifyEngineLogAnomaly,
  classifyUnstructuredEngineLog,
} from './logAlerts.ts'

test('plain stderr output is NOT unconditionally classified as error', () => {
  const lines = [
    '[stderr]   warnings.warn("Revert to STA COM threading mode", UserWarning)',
    '[stderr]   File "E:\\Xairlepl\\com\\NekoPilot\\server\\app.py", line 42, in run',
    '[stderr] Starting worker subprocess...',
    '[supervisor] Engine requested controlled restart (exit 75); relaunching...',
  ]
  for (const line of lines) {
    const anomaly = classifyEngineLogAnomaly(line)
    assert.equal(anomaly, null, `expected null anomaly for: ${line}`)
    const body = line.replace(/^\[(stdout|stderr|supervisor)\]\s?/i, '')
    const stream = line.startsWith('[stderr]') ? 'stderr' : 'supervisor'
    const cls = classifyUnstructuredEngineLog(body, stream)
    assert.equal(cls.level, 'raw', `expected raw level for: ${line}`)
  }
})

test('Python UserWarning and other warnings on stderr classify as warn, never err', () => {
  const warningLines = [
    '[stderr] E:\\Xairlepl\\com\\NekoPilot\\server\\.venv\\Lib\\site-packages\\pywinauto\\__init__.py:80: UserWarning: Revert to STA COM threading mode',
    '[stderr] DeprecationWarning: deprecated API used',
    '[stderr] RuntimeWarning: coroutine was never awaited',
    '[stderr] [WARNING] Fallback OCR backend initialized',
    '[stderr] [WARN] Temporary cache directory recreated',
  ]
  for (const line of warningLines) {
    const anomaly = classifyEngineLogAnomaly(line)
    assert.ok(anomaly, `expected warning anomaly for: ${line}`)
    assert.equal(anomaly.severity, 'warn', `expected warn severity for: ${line}`)
    const body = line.replace(/^\[stderr\]\s?/i, '')
    const cls = classifyUnstructuredEngineLog(body, 'stderr')
    assert.equal(cls.level, 'warn')
    assert.equal(cls.levelText, 'WRN')
  }
})

test('real errors, critical logs, and tracebacks classify as err', () => {
  const errorLines = [
    '[stderr] Traceback (most recent call last):',
    '[stderr] ValueError: invalid window coordinate',
    '[stderr] RuntimeError: CDP socket closed unexpectedly',
    '[stderr] asyncio.exceptions.CancelledError',
    '[stderr] [ERROR] Failed to bind port 8765',
    '[stderr] [CRITICAL] Fatal worker failure',
    '[stderr] CRITICAL: unrecoverable state',
    '[stderr] 2026-12-15 11:40:00 [ERROR] uvicorn.error: Cancel 1 running task(s), timeout graceful shutdown exceeded',
  ]
  for (const line of errorLines) {
    const anomaly = classifyEngineLogAnomaly(line)
    assert.ok(anomaly, `expected error anomaly for: ${line}`)
    assert.equal(anomaly.severity, 'err', `expected err severity for: ${line}`)
  }
})

test('error takes precedence over warning when both tokens appear on one line', () => {
  const line = '[stderr] [ERROR] Failed after UserWarning: unexpected abort'
  const anomaly = classifyEngineLogAnomaly(line)
  assert.ok(anomaly)
  assert.equal(anomaly.severity, 'err')
  const cls = classifyUnstructuredEngineLog(line.replace('[stderr] ', ''), 'stderr')
  assert.equal(cls.level, 'err')
})

test('structured engine logs keep startup notice flag and match alert severity', () => {
  const turboLine =
    '[stderr] 2026-12-15 11:00:00 [WARNING] nekopilot.server: !!! WARNING: TURBO UNRESTRICTED MODE IS ENABLED !!!'
  const turboAnomaly = classifyEngineLogAnomaly(turboLine)
  assert.ok(turboAnomaly)
  assert.equal(turboAnomaly.severity, 'warn')
  assert.equal(turboAnomaly.isStartupNotice, true)

  const infoLine = '[stdout] 2026-12-15 11:00:00 [INFO] nekopilot.tool: ALLOW gui.gui_list_windows (client=oauth, 4.2ms)'
  assert.equal(classifyEngineLogAnomaly(infoLine), null)

  const denyLine = '[stderr] 2026-12-15 11:00:01 [WARNING] nekopilot.tool: DENY gui.gui_tray_action (code=TRAY_ACCESS_BLOCKED)'
  const denyAnomaly = classifyEngineLogAnomaly(denyLine)
  assert.ok(denyAnomaly)
  assert.equal(denyAnomaly.severity, 'warn')

  const http500 = '[stderr] 2026-12-15 11:00:02 [ERROR] nekopilot.http: POST /mcp -> 500 (12.0ms)'
  const httpAnomaly = classifyEngineLogAnomaly(http500)
  assert.ok(httpAnomaly)
  assert.equal(httpAnomaly.severity, 'err')
})
