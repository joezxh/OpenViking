// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { projectApi } from '../api'
import type * as ApiModule from '../api'
import { useProjectAccess, useProjectFeature, useProjects } from '../hooks/use-projects'
import { ProjectListPage } from './project-list-page'
import { ProjectQueryWrapper, projectFixture } from '../test/project-test-utils'

vi.mock('@tanstack/react-router', async () => {
  const { createElement } = await import('react')
  return {
    Link: ({ children, to }: { children: React.ReactNode; to: string }) => createElement('a', { href: to }, children),
    useNavigate: () => vi.fn(),
  }
})

vi.mock('../hooks/use-projects', () => ({
  useProjectAccess: vi.fn(),
  useProjectFeature: vi.fn(),
  useProjects: vi.fn(),
}))

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof ApiModule>('../api')
  return { ...actual, projectApi: { ...actual.projectApi, list: vi.fn() } }
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

beforeEach(() => {
  vi.mocked(useProjectAccess).mockReturnValue({ canAdministrate: true, identityScopeKey: 's', management: true } as ReturnType<typeof useProjectAccess>)
  vi.mocked(useProjectFeature).mockReturnValue({
    data: { enabled: true }, isPending: false, isSuccess: true, isError: false, unavailable: false,
  } as ReturnType<typeof useProjectFeature>)
  vi.mocked(useProjects).mockReturnValue({
    data: { items: [projectFixture()] }, isPending: false, isError: false, refetch: vi.fn(),
  } as ReturnType<typeof useProjects>)
})

it('renders project list and a create action for administrators', () => {
  render(<ProjectListPage management />, { wrapper: ProjectQueryWrapper })
  expect(screen.getByRole('heading', { name: 'Project One' })).toBeTruthy()
  expect(screen.getByRole('link', { name: /Open project/ })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Create / adopt project' })).toBeTruthy()
})

it('hides creation for non-admin members and can show archived', async () => {
  vi.mocked(useProjectAccess).mockReturnValue({ canAdministrate: false, identityScopeKey: 's', management: false } as ReturnType<typeof useProjectAccess>)
  const user = userEvent.setup()
  render(<ProjectListPage />, { wrapper: ProjectQueryWrapper })
  expect(screen.queryByRole('button', { name: 'Create / adopt project' })).toBeNull()
  await user.click(screen.getByRole('checkbox', { name: 'Show archived projects' }))
  expect(useProjects).toHaveBeenLastCalledWith(expect.objectContaining({ includeArchived: true }))
})

it('shows a capability empty state when disabled', () => {
  vi.mocked(useProjectFeature).mockReturnValue({
    data: { enabled: false }, isPending: false, isSuccess: true, isError: false, unavailable: false,
  } as ReturnType<typeof useProjectFeature>)
  render(<ProjectListPage />, { wrapper: ProjectQueryWrapper })
  expect(screen.getByText('Projects are not enabled')).toBeTruthy()
  expect(screen.queryByText('Project One')).toBeNull()
})

it('shows the old-server state for 404 capabilities', () => {
  vi.mocked(useProjectFeature).mockReturnValue({
    isPending: false, isSuccess: false, isError: true, unavailable: true,
  } as ReturnType<typeof useProjectFeature>)
  render(<ProjectListPage />, { wrapper: ProjectQueryWrapper })
  expect(screen.getByText('Project API is unavailable')).toBeTruthy()
})
