// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { projectApi } from '../api'
import type * as ApiModule from '../api'
import { KnowledgeSearch } from './knowledge-search'
import { ProjectQueryWrapper, moduleFixture, projectFixture } from '../test/project-test-utils'

vi.mock('@tanstack/react-router', async () => {
  const { createElement } = await import('react')
  return {
    Link: ({ children, to }: { children: React.ReactNode; to: string }) => createElement('a', { href: to }, children),
    useNavigate: () => vi.fn(),
  }
})

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof ApiModule>('../api')
  return {
    ...actual,
    projectApi: { ...actual.projectApi, searchKnowledge: vi.fn() },
  }
})

afterEach(() => {
  cleanup()
  vi.mocked(projectApi.searchKnowledge).mockReset()
})

it('searches the selected scope and distinguishes project from shared attribution', async () => {
  vi.mocked(projectApi.searchKnowledge).mockResolvedValue({
    items: [
      {
        scope: 'project',
        project_id: 'p1',
        owner_module_id: 'm1',
        area: 'team',
        uri: 'viking://resources/projects/p1/team/a.md',
        title: 'Project decision',
        abstract: 'Use project scoped memory.',
      },
      {
        scope: 'shared',
        owner_project_id: 'p2',
        owner_module_id: 'm9',
        uri: 'viking://resources/shared/p2/public/b.md',
        title: 'Shared standard',
        source_session_id: 'session-9',
        publisher: 'alice',
      },
    ],
  })
  const user = userEvent.setup()
  render(
    <KnowledgeSearch
      project={projectFixture()}
      modules={[moduleFixture()]}
      canAdministrate={false}
    />,
    { wrapper: ProjectQueryWrapper },
  )

  await user.type(screen.getByLabelText('Search project knowledge'), 'memory')
  await user.selectOptions(screen.getByLabelText('Source scope'), 'all')
  await user.click(screen.getByRole('button', { name: 'Search' }))

  await waitFor(() => expect(projectApi.searchKnowledge).toHaveBeenCalledWith('p1', expect.objectContaining({
    query: 'memory',
    scopes: ['project', 'shared'],
    limit: 30,
  })))
  expect(await screen.findByText('Project decision')).toBeTruthy()
  expect(screen.getByText('Shared standard')).toBeTruthy()
  expect(screen.getAllByText('Shared knowledge').length).toBeGreaterThan(0)
  expect(screen.getAllByText('This project').length).toBeGreaterThan(0)
  expect(screen.getByText('p2')).toBeTruthy()
  expect(screen.getByText('session-9')).toBeTruthy()
  expect(screen.getByText('alice')).toBeTruthy()
})

it('does not offer module filtering or technical URIs to sales', async () => {
  vi.mocked(projectApi.searchKnowledge).mockResolvedValue({
    results: [{
      scope: 'shared',
      owner_project_id: 'p2',
      uri: 'viking://resources/shared/tech/secret.md',
      title: 'Visible business result',
    }],
  })
  const user = userEvent.setup()
  render(
    <KnowledgeSearch
      project={projectFixture({ permissions: { can_manage: false, can_read_technical: false, writable_areas: ['public'] } })}
      modules={[moduleFixture()]}
      canAdministrate={false}
    />,
    { wrapper: ProjectQueryWrapper },
  )
  expect(screen.queryByLabelText('Module')).toBeNull()
  await user.type(screen.getByLabelText('Search project knowledge'), 'plan')
  await user.click(screen.getByRole('button', { name: 'Search' }))
  expect(await screen.findByText('Visible business result')).toBeTruthy()
  expect(screen.queryByText('viking://resources/shared/tech/secret.md')).toBeNull()
  expect(screen.queryByText('m9')).toBeNull()
})
