// Where the engine runs: on this computer (the app starts it) or on a department
// server on the hospital network (the app connects with a per-workstation key).
//
// Hospital IT can preset the server for every workstation with environment variables
// (CLINIC_ENGINE_URL, plus CLINIC_ENGINE_KEY_FILE pointing at a file holding the key);
// those win over what is saved here. A key typed into the app is stored encrypted with
// the operating system's keychain (safeStorage), never in plain text.

import { app, safeStorage } from 'electron'
import * as fs from 'fs'
import * as path from 'path'

import type { EngineSettingsInput, EngineSettingsView } from '../shared/sidecar'

interface Stored {
  mode: 'local' | 'server'
  url: string
  key: string | null // base64 of the safeStorage-encrypted key
}

export interface EngineSettings {
  mode: 'local' | 'server'
  url: string
  key: string | null
  managed: boolean
}

const DEFAULTS: Stored = { mode: 'local', url: '', key: null }

function file(): string {
  return path.join(app.getPath('userData'), 'engine.json')
}

function readStored(): Stored {
  try {
    return { ...DEFAULTS, ...(JSON.parse(fs.readFileSync(file(), 'utf-8')) as Partial<Stored>) }
  } catch {
    return { ...DEFAULTS }
  }
}

export function loadEngineSettings(): EngineSettings {
  const envUrl = process.env['CLINIC_ENGINE_URL']
  if (envUrl) {
    const keyFile = process.env['CLINIC_ENGINE_KEY_FILE']
    const key = keyFile ? fs.readFileSync(keyFile, 'utf-8').trim() : null
    return { mode: 'server', url: envUrl, key, managed: true }
  }
  const stored = readStored()
  let key: string | null = null
  if (stored.key && safeStorage.isEncryptionAvailable()) {
    try {
      key = safeStorage.decryptString(Buffer.from(stored.key, 'base64'))
    } catch {
      key = null // keychain changed: the key has to be entered again
    }
  }
  return { mode: stored.mode, url: stored.url, key, managed: false }
}

export function viewEngineSettings(s: EngineSettings): EngineSettingsView {
  return { mode: s.mode, url: s.url, hasKey: Boolean(s.key), managed: s.managed }
}

/** Checks the input (it comes over IPC) and saves it. A key of null keeps the saved one. */
export function saveEngineSettings(input: unknown): void {
  const i = input as Partial<EngineSettingsInput> | null
  if (!i || (i.mode !== 'local' && i.mode !== 'server')) throw new Error('Invalid engine mode')
  const url = typeof i.url === 'string' ? i.url.trim() : ''
  if (i.mode === 'server') validateServerUrl(url)
  const stored = readStored()
  let key = stored.key
  if (typeof i.key === 'string' && i.key.trim()) {
    if (!safeStorage.isEncryptionAvailable()) {
      throw new Error(
        'This system has no keychain to store the key safely; ask IT to set CLINIC_ENGINE_KEY_FILE.'
      )
    }
    key = safeStorage.encryptString(i.key.trim()).toString('base64')
  }
  const next: Stored = { mode: i.mode, url, key }
  fs.mkdirSync(path.dirname(file()), { recursive: true })
  fs.writeFileSync(file(), JSON.stringify(next, null, 2), { encoding: 'utf-8', mode: 0o600 })
}

/** Only https on the network; plain http only to this machine (for testing a server locally). */
export function validateServerUrl(url: string): URL {
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    throw new Error('Enter the server address, e.g. https://dictation.klinik.local:8443')
  }
  const loopback = ['127.0.0.1', 'localhost', '[::1]'].includes(parsed.hostname)
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && loopback)) {
    throw new Error('The server address must start with https://')
  }
  if (parsed.pathname !== '/' || parsed.search || parsed.hash) {
    throw new Error('Enter only the server address, without a path')
  }
  return parsed
}
