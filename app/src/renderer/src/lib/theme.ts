export type Theme = 'light' | 'dark'

const STORAGE_KEY = 'clinic-dictation.theme'

export function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem(STORAGE_KEY)
    if (saved === 'light' || saved === 'dark') return saved
  } catch {
    // Storage unavailable: use the existing light appearance.
  }
  return 'light'
}

export function rememberTheme(theme: Theme): void {
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    // Not remembered; the choice still applies until the app closes.
  }
}
