// Microphone → 16 kHz mono 16-bit PCM, using public/pcm-recorder-worklet.js.

const TARGET_RATE = 16_000

export interface MicRecorderEvents {
  /** ~100 ms of 16 kHz 16-bit PCM. Never called while paused. */
  onAudio: (pcm: Int16Array) => void
  /** RMS level of the latest chunk, 0..1. */
  onLevel: (level: number) => void
  onError: (message: string) => void
}

export class MicRecorder {
  private stream: MediaStream | null = null
  private ctx: AudioContext | null = null
  private node: AudioWorkletNode | null = null
  private pulseCapture = false
  private paused = false
  private removeAudioListener: (() => void) | null = null
  private removeErrorListener: (() => void) | null = null

  constructor(private readonly events: MicRecorderEvents) {}

  async start(): Promise<void> {
    try {
      this.removeAudioListener = window.api.mic.onAudio((data) => {
        if (this.paused) return
        const pcm = new Int16Array(data)
        this.events.onAudio(pcm)
        let sum = 0
        for (const sample of pcm) sum += sample * sample
        this.events.onLevel(pcm.length ? Math.sqrt(sum / pcm.length) / 32768 : 0)
      })
      this.removeErrorListener = window.api.mic.onCaptureError((message) => {
        this.events.onError(`PulseAudio microphone capture failed: ${message}`)
      })
      this.pulseCapture = await window.api.mic.startCapture()
      if (this.pulseCapture) return

      this.removeAudioListener()
      this.removeAudioListener = null
      this.removeErrorListener()
      this.removeErrorListener = null
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const nativeRate = this.stream.getAudioTracks()[0].getSettings().sampleRate || 48_000
      this.ctx = new AudioContext({ sampleRate: nativeRate })
      await this.ctx.audioWorklet.addModule('./pcm-recorder-worklet.js')
      this.node = new AudioWorkletNode(this.ctx, 'pcm-recorder', {
        processorOptions: { targetSampleRateHz: TARGET_RATE }
      })
      this.node.port.onmessage = (event: MessageEvent) => {
        if (event.data?.type !== 'audio') return
        this.events.onAudio(new Int16Array(event.data.data))
        this.events.onLevel(event.data.level)
      }
      // Not connected to the speakers: we only listen, never play back.
      this.ctx.createMediaStreamSource(this.stream).connect(this.node)
    } catch (err) {
      console.error('Error starting MicRecorder', err)
      await this.stop()
      throw err
    }
  }

  pause(): void {
    this.paused = true
    if (this.pulseCapture) {
      this.events.onLevel(0)
      return
    }
    this.node?.port.postMessage({ type: 'pause' })
    this.events.onLevel(0)
  }

  resume(): void {
    this.paused = false
    if (this.pulseCapture) return
    this.node?.port.postMessage({ type: 'resume' })
  }

  async stop(): Promise<void> {
    this.removeAudioListener?.()
    this.removeAudioListener = null
    this.removeErrorListener?.()
    this.removeErrorListener = null
    if (this.pulseCapture) {
      await window.api.mic.stopCapture()
      this.pulseCapture = false
    }
    if (this.node) {
      this.node.port.onmessage = null
      this.node.disconnect()
      this.node = null
    }
    this.stream?.getTracks().forEach((t) => t.stop())
    this.stream = null
    await this.ctx?.close()
    this.ctx = null
  }
}
