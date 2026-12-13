import { projectApi } from '#/features/projects/api'
import { useAppConnection } from '#/features/connection/hooks/use-app-connection'
import { SidebarMenuButton, SidebarMenuItem } from '#/shared/ui/sidebar'
import { Link } from '@tanstack/react-router'
import { FolderKanbanIcon } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

/**
 * Navigation affordance only: probe the project feature flag without a
 * react-query dependency so the management navigation renders in every
 * shell harness (the real app mounts QueryClientProvider at the root entry,
 * but lightweight shells and tests do not).
 */
export function ProjectNavigationLink({ active }: { active: boolean }) {
  const { t } = useTranslation('appShell')
  const appConnection = useAppConnection()
  const { identityScopeKey, studioMode } = appConnection
  // Some shell test harnesses mount the navigation with a stubbed context
  // whose connection is absent at runtime despite the declared type.
  const connection = appConnection.connection as
    | { baseUrl?: string; apiKey?: string; adminApiKey?: string }
    | undefined
  const [enabled, setEnabled] = useState(false)
  const baseUrl = connection?.baseUrl || ''
  const hasCredential = Boolean(connection?.apiKey || connection?.adminApiKey)
  useEffect(() => {
    let cancelled = false
    if (!baseUrl || !hasCredential) {
      setEnabled(false)
      return
    }
    Promise.resolve()
      .then(() => projectApi.capabilities())
      .then((data) => {
        if (!cancelled) setEnabled(data.enabled === true)
      })
      .catch(() => {
        if (!cancelled) setEnabled(false)
      })
    return () => {
      cancelled = true
    }
  }, [baseUrl, hasCredential, identityScopeKey, studioMode])
  if (!enabled) return null
  return (
    <SidebarMenuItem>
      <SidebarMenuButton
        render={<Link to="/admin/projects" />}
        isActive={active}
        tooltip={t('adminNavigation.projectManagement')}
        className="min-h-8 h-auto rounded-lg px-2.5 text-[13px] leading-[22px] data-[active=true]:font-semibold [&>svg:first-child]:size-4! [&>svg:first-child]:bg-transparent! [&>svg:first-child]:p-0! [&>svg:first-child]:shadow-none!"
      >
        <FolderKanbanIcon />
        <span>{t('adminNavigation.projectManagement')}</span>
      </SidebarMenuButton>
    </SidebarMenuItem>
  )
}