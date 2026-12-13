// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { projectApi } from '../api'
import type * as ApiModule from '../api'
import { useProject, useProjectAccess } from '../hooks/use-projects'
import type * as HooksModule from '../hooks/use-projects'
import { ProjectDetailPage } from './project-detail-page'
import { ProjectQueryWrapper, createTestQueryClient, moduleFixture, projectFixture } from '../test/project-test-utils'

vi.mock('@tanstack/react-router', async () => {
  const { createElement } = await import('react')
  return {
    Link: ({ children, to }: { children: React.ReactNode; to: string }) => createElement('a', { href: to }, children),
    useNavigate: () => vi.fn(),
  }
})

vi.mock('../hooks/use-projects', async () => {
  const actual = await vi.importActual<typeof HooksModule>('../hooks/use-projects')
  return {
    ...actual,
    useProjectAccess: vi.fn(),
    useProjectFeature: () => ({ data: { enabled: true }, isPending: false, isSuccess: true }),
    useProject: vi.fn(() => ({
      data: projectFixture(),
      isPending: false,
      isError: false,
      refetch: vi.fn(),
    })),
    useProjectModules: () => ({
      data: [moduleFixture(), moduleFixture({ module_id: 'm2', name: 'UI', path: 'ui', parent_id: 'm1', sort_order: 1 })],
      isPending: false,
      isError: false,
      refetch: vi.fn(),
    }),
  }
})

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof ApiModule>('../api')
  return {
    ...actual,
    projectApi: {
      ...actual.projectApi,
      members: vi.fn().mockResolvedValue({ items: [{ user_id: 'u1', roles: ['dev'] }] }),
      setMemberRoles: vi.fn().mockResolvedValue({ user_id: 'u1', roles: ['sales'] }),
      removeMember: vi.fn().mockResolvedValue({}),
      createModule: vi.fn().mockResolvedValue({ module_id: 'm-new', project_id: 'p1' }),
      archive: vi.fn().mockResolvedValue({}),
      restore: vi.fn().mockResolvedValue({}),
      projectSessions: vi.fn().mockResolvedValue({ items: [] }),
      manifestFiles: vi.fn().mockResolvedValue({ snapshot: null, items: [] }),
      gitStatus: vi.fn().mockRejectedValue(Object.assign(new Error('missing'), { statusCode: 404 })),
      localManifests: vi.fn().mockRejectedValue(Object.assign(new Error('missing'), { statusCode: 404 })),
    },
  }
})

const accessMock = vi.mocked(useProjectAccess)

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

beforeEach(() => {
  vi.mocked(useProject).mockReturnValue({
    data: projectFixture(),
    isPending: false,
    isError: false,
    refetch: vi.fn(),
  } as ReturnType<typeof useProject>)
  accessMock.mockReturnValue({
    canAdministrate: true,
    identityScopeKey: 'scope',
    management: true,
  } as ReturnType<typeof useProjectAccess>)
})

describe('ProjectDetailPage access controls', () => {
  it('hides technical modules, distillation and all management actions for sales', async () => {
    const salesProject = projectFixture({
      roles: ['sales'],
      permissions: { can_manage: false, can_read_technical: false, writable_areas: ['public'] },
    })
    vi.mocked(useProject).mockReturnValue({
      data: salesProject,
      isPending: false,
      isError: false,
      refetch: vi.fn(),
    } as ReturnType<typeof useProject>)

    render(<ProjectDetailPage projectId="p1" management />, { wrapper: ProjectQueryWrapper })

    expect(screen.queryByRole('button', { name: 'Archive' })).toBeNull()
    expect(screen.queryByRole('tab', { name: 'Modules' })).toBeNull()
    expect(screen.queryByRole('tab', { name: 'Distillation' })).toBeNull()
    expect(screen.queryByRole('tab', { name: 'Git & manifests' })).toBeNull()
    expect(screen.getByText(/Technical paths/)).toBeTruthy()
    expect(screen.getByText('Sales')).toBeTruthy()
    expect(screen.queryByText('Default module')).toBeNull()
    expect(screen.queryByText('viking://resources/projects/p1')).toBeNull()
    expect(screen.queryByText('dev-group')).toBeNull()

    await userEvent.click(screen.getByRole('tab', { name: 'Members' }))
    expect(screen.getByText(/Only project administrators/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Edit roles' })).toBeNull()
    expect(projectApi.members).not.toHaveBeenCalled()
  })

  it('does not expose project mutations to a non-admin even if can_manage is true', async () => {
    accessMock.mockReturnValue({ canAdministrate: false, identityScopeKey: 'scope', management: false } as ReturnType<typeof useProjectAccess>)
    render(<ProjectDetailPage projectId="p1" />, { wrapper: ProjectQueryWrapper })
    expect(screen.queryByRole('button', { name: 'Archive' })).toBeNull()
    await userEvent.click(screen.getByRole('tab', { name: 'Members' }))
    expect(screen.queryByRole('button', { name: 'Edit roles' })).toBeNull()
  })

  it('invalidates the actual module and detail query keys after creating a module', async () => {
    const user = userEvent.setup()
    const queryClient = createTestQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    vi.mocked(projectApi.createModule).mockResolvedValue(moduleFixture())
    render(
      <QueryClientProvider client={queryClient}>
        <ProjectDetailPage projectId="p1" management />
      </QueryClientProvider>,
    )

    await user.click(screen.getByRole('tab', { name: 'Modules' }))
    await user.click(screen.getByRole('button', { name: 'Create module' }))
    await user.type(screen.getByLabelText('Name'), 'API')
    await user.type(screen.getByLabelText('Relative path'), 'api')
    await user.click(screen.getAllByRole('button', { name: 'Create module' }).at(-1)!)

    await waitFor(() => expect(projectApi.createModule).toHaveBeenCalledWith('p1', expect.objectContaining({
      name: 'API', path: 'api', parent_id: null,
    })))
    await waitFor(() => {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['projects', 'scope', true, 'modules'] })
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['projects', 'scope', true, 'detail'] })
    })
  })

  it('allows an admin to edit member roles and archive with confirmation', async () => {
    const user = userEvent.setup()
    render(<ProjectDetailPage projectId="p1" management />, { wrapper: ProjectQueryWrapper })

    await user.click(screen.getByRole('tab', { name: 'Members' }))
    expect(await screen.findByRole('button', { name: 'Edit roles' })).toBeTruthy()
    await user.click(screen.getByRole('button', { name: 'Edit roles' }))
    const sales = screen.getAllByRole('checkbox').at(-1)!
    await user.click(sales)
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(projectApi.setMemberRoles).toHaveBeenCalledWith('p1', 'u1', ['dev', 'sales']))

    await user.click(screen.getByRole('button', { name: 'Archive' }))
    expect(await screen.findByText('Archive this project?')).toBeTruthy()
    const confirm = screen.getAllByRole('button', { name: 'Archive' }).at(-1)!
    await user.click(confirm)
    await waitFor(() => expect(projectApi.archive).toHaveBeenCalledWith('p1'))
  })
})
