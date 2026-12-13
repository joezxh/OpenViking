import { useAppConnection } from '#/features/connection/hooks/use-app-connection'
import { useStudioService } from '#/features/connection/hooks/use-studio-service'
import { resolveStudioManagementCapabilities } from '#/features/connection/lib/studio-permissions'
import { useQuery } from '@tanstack/react-query'
import { isProjectFeatureUnavailable, projectApi } from '../api'

export function projectScopeKey(identityScopeKey: string, management: boolean) {
  return ['projects', identityScopeKey, management] as const
}

export function useProjectAccess() {
  const app = useAppConnection()
  const { provider } = useStudioService()
  const { connection, connectionRole, identityScopeKey, isConnectionRoleLoading, serverMode } = app
  const management = app.studioMode === 'management'
  // Test harnesses and bare tool routes may mount project affordances with a
  // stubbed connection context; degrade to a disabled access instead of throwing.
  const maybeConnection = connection as
    | { baseUrl?: string; apiKey?: string; adminApiKey?: string }
    | undefined
  const adminApiKey = maybeConnection?.adminApiKey
  const active = typeof adminApiKey === 'string' && adminApiKey ? maybeConnection : null
  const capabilities = resolveStudioManagementCapabilities({
    serviceProvider: provider,
    hasControlCredential: Boolean(active?.adminApiKey.trim()),
    isRoleLoading: isConnectionRoleLoading,
    role: connectionRole,
    serverMode,
  })
  const canAdministrate =
    Boolean(active) &&
    !isConnectionRoleLoading &&
    connectionRole !== 'unknown' &&
    capabilities.canManageUsers
  const credential = active
    ? management
      ? active.adminApiKey || active.apiKey
      : active.apiKey || active.adminApiKey
    : ''
  return {
    connection: active,
    canAdministrate,
    identityScopeKey,
    isConnectionRoleLoading,
    management,
    credential,
    enabled: Boolean(active && active.baseUrl && credential),
  }
}

export function useProjectCapabilities() {
  const access = useProjectAccess()
  return useQuery({
    queryKey: ['projects', 'capabilities', access.identityScopeKey, access.management],
    queryFn: () => projectApi.capabilities(),
    enabled: access.enabled,
    staleTime: 60_000,
    retry: false,
    meta: { preserveProjectFeatureProbe: true },
    select: (data) => ({ ...data, supported: true }),
  })
}

export function useProjectFeature() {
  const query = useProjectCapabilities()
  const unavailable =
    query.isError && isProjectFeatureUnavailable(query.error)
  return {
    ...query,
    supported: query.data?.enabled === true,
    unavailable,
    visible: query.data?.enabled === true,
  }
}

export function useProjects(options?: {
  includeArchived?: boolean
  enabled?: boolean
}) {
  const access = useProjectAccess()
  const feature = useProjectCapabilities()
  const includeArchived = options?.includeArchived ?? false
  return useQuery({
    queryKey: [
      'projects',
      'list',
      access.identityScopeKey,
      access.management,
      includeArchived,
    ],
    queryFn: () => projectApi.list(includeArchived),
    enabled: access.enabled && feature.data?.enabled === true && (options?.enabled ?? true),
    retry: false,
  })
}

export function useProject(projectId: string | undefined) {
  const access = useProjectAccess()
  const feature = useProjectCapabilities()
  return useQuery({
    queryKey: [
      'projects',
      'detail',
      access.identityScopeKey,
      access.management,
      projectId,
    ],
    queryFn: () => projectApi.get(projectId!),
    enabled: access.enabled && feature.data?.enabled === true && Boolean(projectId),
    retry: false,
  })
}

export function useProjectModules(projectId: string | undefined) {
  const access = useProjectAccess()
  const feature = useProjectCapabilities()
  return useQuery({
    queryKey: [
      'projects',
      'modules',
      access.identityScopeKey,
      access.management,
      projectId,
    ],
    queryFn: () => projectApi.modules(projectId!),
    enabled: access.enabled && feature.data?.enabled === true && Boolean(projectId),
    retry: false,
  })
}