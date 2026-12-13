import '#/i18n'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { vi } from 'vitest'
import type { Project, ProjectModule } from '../api'

export function createTestQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0, staleTime: 0 },
      mutations: { retry: false },
    },
  })
}

export function ProjectQueryWrapper({ children }: { children: ReactNode }) {
  const client = createTestQueryClient()
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

export function projectFixture(overrides: Partial<Project> = {}): Project {
  return {
    id: 'p1',
    name: 'Project One',
    description: 'A test project',
    status: 'active',
    revision: 3,
    knowledge_root: 'viking://resources/projects/p1',
    role_groups: { dev: 'dev-group', pm: 'pm-group', eng: 'eng-group', sales: 'sales-group' },
    default_module_id: 'm1',
    roles: ['dev'],
    permissions: {
      can_manage: true,
      can_read_technical: true,
      writable_areas: ['team', 'tech'],
    },
    ...overrides,
  }
}

export function moduleFixture(overrides: Partial<ProjectModule> = {}): ProjectModule {
  return {
    module_id: 'm1',
    project_id: 'p1',
    parent_id: null,
    name: 'Core',
    path: 'core',
    description: 'Core module',
    sort_order: 0,
    is_leaf: true,
    revision: 1,
    ...overrides,
  }
}

export const navigateMock = vi.fn()

export function RouterLinkMock({
  children,
  to,
  params: _params,
  ...props
}: {
  children: ReactNode
  to: string
  params?: Record<string, string>
  [key: string]: unknown
}) {
  return <a href={to} {...props}>{children}</a>
}
