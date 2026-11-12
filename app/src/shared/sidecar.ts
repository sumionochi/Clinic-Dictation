// Types shared by the main process, preload bridge and renderer.

export type SidecarStatus = 'stopped' | 'starting' | 'running' | 'stopping' | 'error'

export interface SidecarState {
  status: SidecarStatus
  port: number | null
  version: string | null
  error: string | null
  /** Where the engine runs; for a server, its address. */
  location: { mode: 'local' } | { mode: 'server'; url: string }
  /** The speech backend the engine chose (MLX, CUDA or CPU), from /health. */
  speech: SpeechInfo | null
}

export interface SpeechInfo {
  backend: string
  device: string
  final_model: string
  live_model: string
  compute_type: string | null
  diarizer: string
}

/** Engine settings as the renderer sees them: the key itself never leaves the main process. */
export interface EngineSettingsView {
  mode: 'local' | 'server'
  url: string
  hasKey: boolean
  /** Preset by hospital IT through environment variables: read-only in the app. */
  managed: boolean
}

export interface EngineSettingsInput {
  mode: 'local' | 'server'
  url: string
  /** A new key, or null to keep the saved one. */
  key: string | null
}

/** The app's interface language. */
export type UiLanguage = 'en' | 'de'

export type MicStatus = 'not-determined' | 'granted' | 'denied' | 'restricted' | 'unknown'

export type HttpMethod = 'GET' | 'POST' | 'DELETE'

export interface SidecarResponse {
  ok: boolean
  status: number
  body: unknown
}
