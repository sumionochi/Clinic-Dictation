import { spawn, type ChildProcess } from 'child_process'
import { session, systemPreferences } from 'electron'
import type { WebContents } from 'electron'

import type { MicStatus } from '../shared/sidecar'

interface PulseCapture {
  process: ChildProcess
  sender: WebContents
  onDestroyed: () => void
  stopping: boolean
  started: boolean
  failed: boolean
  stderr: string
  trailingByte: number | null
}

const pulseCaptures = new Map<number, PulseCapture>()

function removePulseCapture(senderId: number, capture: PulseCapture): void {
  if (pulseCaptures.get(senderId) === capture) pulseCaptures.delete(senderId)
  capture.sender.removeListener('destroyed', capture.onDestroyed)
}

export function getMicStatus(): MicStatus {
  if (process.platform !== 'darwin' && process.platform !== 'win32') return 'granted'
  return systemPreferences.getMediaAccessStatus('microphone')
}

/** Shows the macOS microphone prompt the first time; afterwards returns the saved answer. */
export async function requestMicAccess(): Promise<MicStatus> {
  if (process.platform === 'darwin') {
    await systemPreferences.askForMediaAccess('microphone')
  }
  return getMicStatus()
}

/** Uses the Linux PulseAudio source directly when Chromium cannot enumerate it. */
export async function startPulseCapture(sender: WebContents): Promise<boolean> {
  if (process.platform !== 'linux') return false
  if (pulseCaptures.has(sender.id)) throw new Error('Microphone capture is already running')

  const child = spawn('parec', [
    '--raw',
    '--device=@DEFAULT_SOURCE@',
    '--format=s16le',
    '--rate=16000',
    '--channels=1'
  ])
  const capture: PulseCapture = {
    process: child,
    sender,
    onDestroyed: () => void stopPulseCapture(sender.id),
    stopping: false,
    started: false,
    failed: false,
    stderr: '',
    trailingByte: null
  }
  pulseCaptures.set(sender.id, capture)

  child.once('spawn', () => {
    capture.started = true
  })
  child.stdout?.on('data', (data: Buffer) => {
    if (sender.isDestroyed()) return
    let pcm = Uint8Array.from(data)
    if (capture.trailingByte !== null) {
      const combined = new Uint8Array(pcm.length + 1)
      combined[0] = capture.trailingByte
      combined.set(pcm, 1)
      pcm = combined
      capture.trailingByte = null
    }
    if (pcm.length % 2 !== 0) {
      capture.trailingByte = pcm[pcm.length - 1]
      pcm = pcm.subarray(0, pcm.length - 1)
    }
    if (pcm.length > 0) sender.send('mic:audio', pcm.slice().buffer)
  })
  child.stderr?.on('data', (data: Buffer) => {
    capture.stderr = (capture.stderr + data.toString()).slice(-4000)
  })
  child.on('error', (error) => {
    capture.failed = true
    if (capture.started && !sender.isDestroyed()) {
      sender.send('mic:captureError', error.message)
    }
  })
  child.on('exit', (code, signal) => {
    removePulseCapture(sender.id, capture)
    if (!capture.started || capture.stopping || capture.failed || sender.isDestroyed()) return
    const detail = capture.stderr.trim() || `parec exited (${signal ?? code ?? 'unknown'})`
    sender.send('mic:captureError', detail)
  })
  sender.once('destroyed', capture.onDestroyed)

  try {
    await new Promise<void>((resolve, reject) => {
      child.once('spawn', resolve)
      child.once('error', reject)
    })
  } catch (error) {
    removePulseCapture(sender.id, capture)
    if (typeof error === 'object' && error !== null && 'code' in error && error.code === 'ENOENT') {
      return false
    }
    throw new Error(
      `Could not start PulseAudio microphone capture: ${
        error instanceof Error ? error.message : String(error)
      }`,
      { cause: error }
    )
  }
  return true
}

export async function stopPulseCapture(senderId: number): Promise<void> {
  const capture = pulseCaptures.get(senderId)
  if (!capture) return

  removePulseCapture(senderId, capture)
  capture.stopping = true
  if (capture.process.exitCode !== null || capture.process.signalCode !== null) return

  await new Promise<void>((resolve) => {
    const timeout = setTimeout(() => {
      capture.process.kill('SIGKILL')
      resolve()
    }, 2000)
    capture.process.once('exit', () => {
      clearTimeout(timeout)
      resolve()
    })
    capture.process.kill('SIGTERM')
  })
}

/**
 * The renderer may use the microphone and nothing else: no camera, screen capture,
 * location, notifications or other web permissions.
 */
export function restrictWebPermissions(): void {
  const ses = session.defaultSession
  ses.setPermissionRequestHandler((_webContents, permission, callback, details) => {
    const audioOnly =
      permission === 'media' &&
      'mediaTypes' in details &&
      (details.mediaTypes ?? []).every((type) => type === 'audio')
    callback(audioOnly)
  })
  ses.setPermissionCheckHandler((_webContents, permission) => permission === 'media')
}
