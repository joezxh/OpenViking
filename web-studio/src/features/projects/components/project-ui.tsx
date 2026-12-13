import { ErrorMessage } from '#/shared/components/error-message'
import { Badge } from '#/shared/ui/badge'
import { Button } from '#/shared/ui/button'
import { Card, CardContent } from '#/shared/ui/card'
import { LoaderCircleIcon, LockKeyholeIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { ProjectRole, ProjectStatus } from '../api'
import { formatProjectDate } from '../lib/project-access'

export function ProjectPageHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
      <div className="min-w-0 space-y-1">
        <h1 className="truncate text-xl font-semibold tracking-tight">{title}</h1>
        {description ? (
          <p className="max-w-3xl text-sm text-muted-foreground">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap gap-2">{actions}</div> : null}
    </header>
  )
}

export function ProjectLoading({ label }: { label?: string }) {
  const { t } = useTranslation('projects')
  return (
    <div role="status" className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
      <LoaderCircleIcon className="size-4 animate-spin" />
      {label ?? t('states.loading')}
    </div>
  )
}

export function ProjectError({
  error,
  onRetry,
}: {
  error: unknown
  onRetry?: () => void
}) {
  const { t } = useTranslation('projects')
  return (
    <div className="grid gap-3">
      <ErrorMessage error={error instanceof Error ? error : String(error)} />
      {onRetry ? (
        <Button variant="outline" size="sm" onClick={onRetry} className="w-fit">
          {t('actions.retry')}
        </Button>
      ) : null}
    </div>
  )
}

export function ProjectEmpty({
  title,
  description,
  action,
}: {
  title: string
  description?: string
  action?: ReactNode
}) {
  return (
    <Card>
      <CardContent className="flex min-h-40 flex-col items-center justify-center gap-2 p-8 text-center">
        <p className="font-medium">{title}</p>
        {description ? (
          <p className="max-w-lg text-sm text-muted-foreground">{description}</p>
        ) : null}
        {action ? <div className="pt-2">{action}</div> : null}
      </CardContent>
    </Card>
  )
}

export function ProjectUnavailable({ unsupported = false }: { unsupported?: boolean }) {
  const { t } = useTranslation('projects')
  return (
    <ProjectEmpty
      title={t(unsupported ? 'states.unsupportedTitle' : 'states.disabledTitle')}
      description={t(
        unsupported ? 'states.unsupportedDescription' : 'states.disabledDescription',
      )}
    />
  )
}

export function TechnicalHidden() {
  const { t } = useTranslation('projects')
  return (
    <div className="flex items-center gap-2 rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
      <LockKeyholeIcon className="size-4" />
      {t('technical.hiddenForRole')}
    </div>
  )
}

export function StatusBadge({ status }: { status: ProjectStatus | string }) {
  const { t } = useTranslation('projects')
  return (
    <Badge variant={status === 'archived' ? 'secondary' : 'outline'}>
      {t(`status.${status === 'archived' ? 'archived' : 'active'}`)}
    </Badge>
  )
}

export function RoleBadges({ roles }: { roles: ProjectRole[] | undefined }) {
  const { t } = useTranslation('projects')
  if (!roles?.length) return <span className="text-muted-foreground">—</span>
  return (
    <span className="flex flex-wrap gap-1">
      {roles.map((role) => (
        <Badge key={role} variant="secondary">
          {t(`roles.${role}`)}
        </Badge>
      ))}
    </span>
  )
}

export function ProjectDate({ value }: { value?: string | null }) {
  const { i18n } = useTranslation()
  return <>{formatProjectDate(value, i18n.resolvedLanguage ?? i18n.language)}</>
}

export function KeyValue({
  label,
  children,
  mono = false,
}: {
  label: string
  children: ReactNode
  mono?: boolean
}) {
  return (
    <div className="grid min-w-0 gap-1">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={`min-w-0 break-words text-sm ${mono ? 'font-mono text-xs' : ''}`}>
        {children || '—'}
      </dd>
    </div>
  )
}
