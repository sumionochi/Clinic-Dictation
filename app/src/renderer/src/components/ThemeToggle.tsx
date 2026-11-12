import { Moon, Sun } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { useI18n } from '@/i18n/i18n'
import type { Theme } from '@/lib/theme'

interface ThemeToggleProps {
  theme: Theme
  onToggle: () => void
}

export function ThemeToggle({ theme, onToggle }: ThemeToggleProps): React.JSX.Element {
  const { t } = useI18n()
  const label = theme === 'dark' ? t('app.theme.light') : t('app.theme.dark')
  const Icon = theme === 'dark' ? Sun : Moon

  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      title={label}
      onClick={onToggle}
    >
      <Icon />
    </Button>
  )
}
