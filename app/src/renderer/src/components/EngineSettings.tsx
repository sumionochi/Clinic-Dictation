import { Server } from 'lucide-react'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue
} from '@/components/ui/select'
import { useI18n } from '@/i18n/i18n'
import type { EngineSettingsView } from '@shared/sidecar'

/** Where the engine runs: on this computer, or on the department server. */
export function EngineSettings(): React.JSX.Element {
  const { t } = useI18n()
  const [open, setOpen] = useState(false)
  const [saved, setSaved] = useState<EngineSettingsView | null>(null)
  const [mode, setMode] = useState<'local' | 'server'>('local')
  const [url, setUrl] = useState('')
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function load(): Promise<void> {
    const s = await window.api.sidecar.getSettings()
    setSaved(s)
    setMode(s.mode)
    setUrl(s.url)
    setKey('')
    setError(null)
  }

  async function save(): Promise<void> {
    setBusy(true)
    setError(null)
    try {
      setSaved(await window.api.sidecar.setSettings({ mode, url, key: key || null }))
      setKey('')
      setOpen(false)
    } catch (e) {
      // Electron prefixes IPC errors with "Error invoking remote method …: Error: ".
      setError(String(e instanceof Error ? e.message : e).replace(/^.*?Error: /, ''))
    } finally {
      setBusy(false)
    }
  }

  const managed = saved?.managed ?? false

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (next) void load()
      }}
    >
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon-xs" aria-label={t('engine.settings')}>
          <Server />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" side="top" className="flex flex-col gap-3">
        <p className="text-xs font-medium text-muted-foreground">{t('engine.settings')}</p>
        {managed && <p className="text-xs text-muted-foreground">{t('engine.managed')}</p>}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="engine-mode">{t('engine.where')}</Label>
          <Select
            value={mode}
            onValueChange={(v) => setMode(v as 'local' | 'server')}
            disabled={managed}
          >
            <SelectTrigger id="engine-mode" size="sm" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="local">{t('engine.local')}</SelectItem>
              <SelectItem value="server">{t('engine.server')}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        {mode === 'server' && (
          <>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="engine-url">{t('engine.url')}</Label>
              <Input
                id="engine-url"
                value={url}
                disabled={managed}
                placeholder="https://dictation.klinik.local:8443"
                onChange={(e) => setUrl(e.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="engine-key">{t('engine.key')}</Label>
              <Input
                id="engine-key"
                type="password"
                value={key}
                disabled={managed}
                autoComplete="off"
                onChange={(e) => setKey(e.target.value)}
              />
              {saved?.hasKey && (
                <p className="text-xs text-muted-foreground">{t('engine.keySaved')}</p>
              )}
            </div>
            <p className="text-xs text-muted-foreground">{t('engine.serverHint')}</p>
          </>
        )}
        {error && <p className="text-xs text-destructive">{error}</p>}
        {!managed && (
          <Button size="sm" disabled={busy} onClick={() => void save()}>
            {t('engine.save')}
          </Button>
        )}
      </PopoverContent>
    </Popover>
  )
}
