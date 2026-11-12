// Adapted from TranscriptionSuite (https://github.com/homelab-00/TranscriptionSuite) —
// dashboard/electron/mlxServerManager.ts: spawning the venv's `python -m uvicorn`,
// adding Homebrew to PATH for Finder-launched apps, and the SIGTERM-then-SIGKILL stop.
// Changed here: binds to 127.0.0.1 only, uses a random port and a per-launch auth token,
// treats the sidecar as ready when /health answers rather than on a log line, runs on
// macOS, Windows and Linux, and can instead connect to a department server.

import { ChildProcess, spawn } from 'child_process'
import { randomBytes } from 'crypto'
import { app, net } from 'electron'
import * as fs from 'fs'
import { createServer } from 'net'
import * as path from 'path'

import type { SidecarResponse, SidecarState, SpeechInfo } from '../shared/sidecar'
import { loadEngineSettings, validateServerUrl } from './engineSettings'

const HOST = '127.0.0.1'
const STARTUP_TIMEOUT_MS = 30_000
const HEALTH_POLL_MS = 250
const STOP_TIMEOUT_MS = 5_000
const PIPE_GRACE_MS = 2_000
const MAX_LOG_LINES = 300
const LOCAL: SidecarState['location'] = { mode: 'local' }

export class SidecarManager {
  private process: ChildProcess | null = null
  private token = ''
  /** Set when connected to a department server instead of a local process. */
  private remote: URL | null = null
  private logs: string[] = []
  private state: SidecarState = idle(LOCAL)

  constructor(private readonly onChange: (state: SidecarState) => void) {}

  getState(): SidecarState {
    return this.state
  }

  getLogs(): string[] {
    return [...this.logs]
  }

  async start(): Promise<void> {
    if (this.state.status === 'running' || this.state.status === 'starting') return
    if (this.process) await this.stop()

    let settings
    try {
      settings = loadEngineSettings()
    } catch (err) {
      this.fail(`Engine settings could not be read: ${(err as Error).message}`, LOCAL)
      return
    }
    if (settings.mode === 'server') {
      await this.connect(settings.url, settings.key)
      return
    }
    this.remote = null

    const sidecarDir = this.sidecarDir()
    const python = venvPython(sidecarDir)
    if (!fs.existsSync(python)) {
      this.fail(`Python environment not found. Run \`uv sync\` in ${sidecarDir} first.`, LOCAL)
      return
    }

    const userData = app.getPath('userData')
    const port = await findFreePort()
    this.token = randomBytes(32).toString('hex')
    this.setState({ ...idle(LOCAL), status: 'starting', port })
    this.log(`[sidecar] starting on ${HOST}:${port}`)

    const child = spawn(
      python,
      [
        '-m',
        'uvicorn',
        'clinic_sidecar.main:create_app',
        '--factory',
        '--host',
        HOST,
        '--port',
        String(port)
      ],
      {
        cwd: sidecarDir,
        env: {
          ...process.env,
          ...macPath(),
          SIDECAR_TOKEN: this.token,
          CLINIC_DATA_DIR: path.join(userData, 'data'),
          CLINIC_TOOLS_DIR: path.join(userData, 'tools'),
          // The sidecar exits when this pipe (its stdin) closes: when we stop it, and when
          // Electron crashes, on every platform.
          CLINIC_PARENT_PIPE: '1',
          // Enables the sidecar's /dev routes (synthetic demo data) only when run from source.
          ...(app.isPackaged ? {} : { CLINIC_DEV: '1' }),
          // Speech models are downloaded here on first use (Hugging Face cache layout).
          // Once they are on disk the sidecar switches Hugging Face offline itself, so a
          // consultation never causes network traffic.
          HF_HOME: path.join(userData, 'models'),
          HF_HUB_DISABLE_TELEMETRY: '1',
          // Without this, output sits in an 8 KB pipe buffer instead of reaching us.
          PYTHONUNBUFFERED: '1',
          // Windows consoles default to a legacy code page; German text must survive.
          PYTHONIOENCODING: 'utf-8'
        },
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true
      }
    )
    this.process = child

    child.stdout?.on('data', (data: Buffer) => this.logChunk(data, ''))
    child.stderr?.on('data', (data: Buffer) => this.logChunk(data, '[stderr] '))
    child.on('error', (err) => {
      this.process = null
      this.fail(`Could not start Python: ${err.message}`)
    })
    child.on('exit', (code, signal) => {
      this.process = null
      const reason = code !== null ? `exit code ${code}` : `signal ${signal}`
      this.log(`[sidecar] exited (${reason})`)
      if (this.state.status === 'stopping') {
        this.setState(idle(this.state.location))
      } else if (this.state.status !== 'error') {
        this.fail(`The engine stopped unexpectedly (${reason}).`)
      }
    })

    await this.waitUntilHealthy(child)
  }

  async stop(): Promise<void> {
    const child = this.process
    if (!child) {
      this.remote = null
      this.setState(idle(this.state.location))
      return
    }
    this.setState({ ...this.state, status: 'stopping' })
    await new Promise<void>((resolve) => {
      // Closing stdin asks the sidecar to shut down cleanly on any platform; SIGTERM and
      // then SIGKILL follow only if it does not.
      const termTimer = setTimeout(() => child.kill('SIGTERM'), PIPE_GRACE_MS)
      const killTimer = setTimeout(() => child.kill('SIGKILL'), STOP_TIMEOUT_MS)
      child.once('exit', () => {
        clearTimeout(termTimer)
        clearTimeout(killTimer)
        resolve()
      })
      child.stdin?.end()
    })
  }

  /** Department server: no local process, just a checked connection. */
  private async connect(url: string, key: string | null): Promise<void> {
    let base: URL
    try {
      base = validateServerUrl(url)
    } catch (err) {
      this.fail((err as Error).message, { mode: 'server', url })
      return
    }
    const location: SidecarState['location'] = { mode: 'server', url: base.origin }
    if (!key) {
      this.fail('No workstation key is saved for the department server.', location)
      return
    }
    this.remote = base
    this.token = key
    this.setState({ ...idle(location), status: 'starting' })
    this.log(`[sidecar] connecting to ${base.origin}`)
    try {
      const res = await this.request('/health', { signal: AbortSignal.timeout(10_000) })
      if (res.status === 401) throw new Error('The server did not accept this workstation key.')
      if (!res.ok) throw new Error(`The server answered ${res.status}.`)
      const body = (await res.json()) as { version?: string; speech?: SpeechInfo | null }
      this.log(`[sidecar] connected (version ${body.version ?? 'unknown'})`)
      this.setState({
        ...this.state,
        status: 'running',
        version: body.version ?? null,
        speech: body.speech ?? null
      })
    } catch (err) {
      this.remote = null
      this.fail(`Could not reach the department server: ${(err as Error).message}`, location)
    }
  }

  async restart(): Promise<void> {
    await this.stop()
    await this.start()
  }

  /** Authenticated request to the sidecar. Only the main process holds the token. */
  async request(route: string, init: RequestInit = {}): Promise<Response> {
    const headers = new Headers(init.headers)
    headers.set('Authorization', `Bearer ${this.token}`)
    if (this.remote) {
      // Chromium's network stack: it trusts the operating system's certificates, so a
      // server certificate from the hospital's own CA works without extra setup.
      return net.fetch(new URL(route, this.remote).toString(), { ...init, headers })
    }
    if (!this.state.port) throw new Error('Sidecar is not running')
    return fetch(`http://${HOST}:${this.state.port}${route}`, { ...init, headers })
  }

  /**
   * JSON request on behalf of the renderer. Inputs come over IPC, so they are
   * checked here rather than trusted: known methods only, and a plain path.
   */
  async callJson(method: unknown, route: unknown, body: unknown): Promise<SidecarResponse> {
    if (method !== 'GET' && method !== 'POST' && method !== 'DELETE') {
      throw new Error(`Method not allowed: ${String(method)}`)
    }
    if (typeof route !== 'string' || !/^\/[A-Za-z0-9/_-]*$/.test(route)) {
      throw new Error(`Invalid route: ${String(route)}`)
    }
    const res = await this.request(route, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body)
    })
    return { ok: res.ok, status: res.status, body: await parseBody(res) }
  }

  /** Raw PCM upload for a recording; ids and payload are checked like callJson's inputs. */
  async postAudio(
    sessionId: unknown,
    recordingId: unknown,
    pcm: unknown
  ): Promise<SidecarResponse> {
    const isId = (v: unknown): v is string => typeof v === 'string' && /^[0-9a-f]{32}$/.test(v)
    if (!isId(sessionId) || !isId(recordingId)) throw new Error('Invalid recording id')
    if (!(pcm instanceof ArrayBuffer)) throw new Error('Audio must be an ArrayBuffer')
    return this.callRaw(
      `/sessions/${sessionId}/recordings/${recordingId}/audio`,
      Buffer.from(pcm),
      'application/octet-stream'
    )
  }

  /** POST binary, expecting binary back; errors come back as the sidecar's JSON detail. */
  async exchangeBinary(
    route: string,
    body: Buffer,
    contentType: string
  ): Promise<{ ok: true; bytes: Buffer } | { ok: false; detail: string }> {
    const res = await this.request(route, {
      method: 'POST',
      headers: { 'Content-Type': contentType },
      body: new Uint8Array(body)
    })
    if (!res.ok) {
      const parsed = (await parseBody(res)) as { detail?: string } | null
      return { ok: false, detail: parsed?.detail ?? `Request failed (${res.status})` }
    }
    return { ok: true, bytes: Buffer.from(await res.arrayBuffer()) }
  }

  private async callRaw(
    route: string,
    body: Buffer,
    contentType: string
  ): Promise<SidecarResponse> {
    const res = await this.request(route, {
      method: 'POST',
      headers: { 'Content-Type': contentType },
      body: new Uint8Array(body)
    })
    return { ok: res.ok, status: res.status, body: await parseBody(res) }
  }

  private async waitUntilHealthy(child: ChildProcess): Promise<void> {
    const deadline = Date.now() + STARTUP_TIMEOUT_MS
    while (Date.now() < deadline) {
      // Gave up already: the process exited or a newer start replaced it.
      if (this.process !== child || this.state.status !== 'starting') return
      try {
        const res = await this.request('/health', { signal: AbortSignal.timeout(1_000) })
        if (res.ok) {
          const body = (await res.json()) as { version?: string; speech?: SpeechInfo | null }
          this.log(`[sidecar] healthy (version ${body.version ?? 'unknown'})`)
          this.setState({
            ...this.state,
            status: 'running',
            version: body.version ?? null,
            speech: body.speech ?? null
          })
          return
        }
      } catch {
        // Not listening yet.
      }
      await new Promise((r) => setTimeout(r, HEALTH_POLL_MS))
    }
    this.fail(`Sidecar did not answer /health within ${STARTUP_TIMEOUT_MS / 1000} s`)
    child.kill('SIGKILL')
  }

  private sidecarDir(): string {
    // In development app.getAppPath() is <repo>/app, so the sidecar sits next to it.
    // Packaged builds will need a bundled path; that comes with packaging.
    return path.resolve(app.getAppPath(), '..', 'sidecar')
  }

  private fail(error: string, location: SidecarState['location'] = this.state.location): void {
    this.log(`[sidecar] error: ${error}`)
    this.setState({ ...idle(location), status: 'error', error })
  }

  private setState(next: SidecarState): void {
    this.state = next
    this.onChange(next)
  }

  private logChunk(data: Buffer, prefix: string): void {
    for (const line of data.toString().split('\n')) {
      if (line.trim()) this.log(prefix + line)
    }
  }

  private log(line: string): void {
    this.logs.push(line)
    if (this.logs.length > MAX_LOG_LINES) this.logs = this.logs.slice(-MAX_LOG_LINES)
    console.log(line)
  }
}

function idle(location: SidecarState['location']): SidecarState {
  return { status: 'stopped', port: null, version: null, error: null, location, speech: null }
}

/** The uv virtual environment's Python: Scripts\\python.exe on Windows, bin/python elsewhere. */
function venvPython(sidecarDir: string): string {
  return process.platform === 'win32'
    ? path.join(sidecarDir, '.venv', 'Scripts', 'python.exe')
    : path.join(sidecarDir, '.venv', 'bin', 'python')
}

/** Apps launched from the macOS Finder only get /usr/bin:/bin:/usr/sbin:/sbin, so tools
 * from Homebrew would be missing. Windows and Linux keep the inherited PATH as it is. */
function macPath(): Record<string, string> {
  if (process.platform !== 'darwin') return {}
  const inherited = process.env.PATH ?? '/usr/bin:/bin:/usr/sbin:/sbin'
  return inherited.includes('/opt/homebrew')
    ? {}
    : { PATH: `/opt/homebrew/bin:/usr/local/bin:${inherited}` }
}

async function parseBody(res: Response): Promise<unknown> {
  const text = await res.text()
  try {
    return text ? JSON.parse(text) : null
  } catch {
    return { detail: text }
  }
}

function findFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer()
    server.unref()
    server.on('error', reject)
    server.listen(0, HOST, () => {
      const address = server.address()
      const port = typeof address === 'object' && address ? address.port : 0
      server.close(() => resolve(port))
    })
  })
}
