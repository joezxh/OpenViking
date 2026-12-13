// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { projectApi } from '../api'
import type * as ApiModule from '../api'
import { DistillPanel } from './distill-panel'
import { ProjectQueryWrapper, moduleFixture, projectFixture } from '../test/project-test-utils'

vi.mock('@tanstack/react-router', async () => {
  const { createElement } = await import('react')
  return {
    Link: ({ children, to }: { children: React.ReactNode; to: string }) => createElement('a', { href: to }, children),
    useNavigate: () => vi.fn(),
  }
})

const candidate = {
  title: 'Original title',
  content: 'Original content',
  area: 'team',
  relative_path: 'decisions/a.md',
  module_id: 'm1',
}

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof ApiModule>('../api')
  return {
    ...actual,
    projectApi: {
      ...actual.projectApi,
      projectSessions: vi.fn(),
      createDistill: vi.fn(),
      getDistill: vi.fn(),
      updateDistillDraft: vi.fn(),
      publishDistill: vi.fn(),
    },
  }
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

it('creates from project sessions, edits a draft, saves and publishes', async () => {
  vi.mocked(projectApi.projectSessions).mockResolvedValue({
    items: [
      { session_id: 's1', title: 'My planning session', project_id: 'p1', module_id: 'm1', can_read_messages: true },
      { session_id: 's2', title: 'Another owner private session', project_id: 'p1', module_id: 'm1', can_read_messages: false },
    ],
  })
  vi.mocked(projectApi.createDistill).mockResolvedValue({
    task_id: 'd1', project_id: 'p1', status: 'draft_ready', kind: 'distill',
    module_id: 'm1', area: 'team', candidates: [candidate], published_uris: [],
  })
  vi.mocked(projectApi.getDistill).mockResolvedValue({
    task_id: 'd1', project_id: 'p1', status: 'draft_ready', kind: 'distill',
    module_id: 'm1', area: 'team', candidates: [candidate], published_uris: [],
  })
  vi.mocked(projectApi.updateDistillDraft).mockImplementation(async (_id, candidates) => ({
    task_id: 'd1', project_id: 'p1', status: 'draft_ready', kind: 'distill',
    module_id: 'm1', area: 'team', candidates, published_uris: [],
  }))
  const publishedTask = {
    task_id: 'd1', project_id: 'p1', status: 'succeeded' as const, kind: 'distill' as const,
    module_id: 'm1', area: 'team', candidates: [{ ...candidate, title: 'Edited title' }], published_uris: ['viking://a.md'],
  }
  let published = false
  vi.mocked(projectApi.publishDistill).mockImplementation(async () => {
    published = true
    return publishedTask
  })
  vi.mocked(projectApi.getDistill).mockImplementation(async () => published
    ? publishedTask
    : {
        task_id: 'd1', project_id: 'p1', status: 'draft_ready', kind: 'distill',
        module_id: 'm1', area: 'team', candidates: [candidate], published_uris: [],
      })

  const user = userEvent.setup()
  render(
    <DistillPanel
      project={projectFixture()}
      modules={[moduleFixture()]}
      queryKey={['test']}
    />,
    { wrapper: ProjectQueryWrapper },
  )

  await user.click(await screen.findByRole('checkbox', { name: /My planning session/ }))
  expect(screen.queryByRole('checkbox', { name: /Another owner private session/ })).toBeNull()
  await waitFor(() => expect(projectApi.projectSessions).toHaveBeenCalledWith('p1', { limit: 200 }))
  await user.click(screen.getByRole('button', { name: 'Generate draft' }))
  await waitFor(() => expect(projectApi.createDistill).toHaveBeenCalledWith('p1', expect.objectContaining({
    session_ids: ['s1'],
    module_id: 'm1',
    area: 'team',
    idempotency_key: expect.any(String),
  })))
  await waitFor(() => expect(projectApi.getDistill).toHaveBeenCalledWith('d1'))
  expect(await screen.findByRole('heading', { name: 'Review draft' })).toBeTruthy()
  expect(await screen.findByDisplayValue('Original title', {}, { timeout: 5000 })).toBeTruthy()
  const title = screen.getByDisplayValue('Original title')
  await user.clear(title)
  await user.type(title, 'Edited title')
  await user.click(screen.getByRole('button', { name: 'Save edits' }))
  await waitFor(() => expect(projectApi.updateDistillDraft).toHaveBeenCalledWith('d1', [expect.objectContaining({ title: 'Edited title' })]))

  await user.click(screen.getByRole('button', { name: 'Publish' }))
  await waitFor(() => expect(projectApi.publishDistill).toHaveBeenCalledWith('d1'))
  expect(await screen.findByText('Published 1 URIs', {}, { timeout: 5000 })).toBeTruthy()
}, 20_000)

it('does not render distillation controls for archived projects or sales', () => {
  const { rerender } = render(
    <DistillPanel project={projectFixture({ status: 'archived' })} modules={[moduleFixture()]} queryKey={['test']} />,
    { wrapper: ProjectQueryWrapper },
  )
  expect(screen.getByText('Distillation is unavailable')).toBeTruthy()
  rerender(
    <DistillPanel
      project={projectFixture({ permissions: { can_manage: false, can_read_technical: false, writable_areas: ['public'] } })}
      modules={[moduleFixture()]}
      queryKey={['test']}
    />,
  )
  expect(screen.getByText('Distillation is unavailable')).toBeTruthy()
  expect(projectApi.projectSessions).not.toHaveBeenCalled()
})
