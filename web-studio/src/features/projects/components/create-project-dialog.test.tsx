// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { projectApi } from '../api'
import type * as ApiModule from '../api'
import { CreateProjectDialog } from './create-project-dialog'
import { ProjectQueryWrapper } from '../test/project-test-utils'

vi.mock('@tanstack/react-router', async () => {
  const { createElement } = await import('react')
  return {
    Link: ({ children, to }: { children: React.ReactNode; to: string }) => createElement('a', { href: to }, children),
    useNavigate: () => vi.fn(),
  }
})

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof ApiModule>('../api')
  return { ...actual, projectApi: { ...actual.projectApi, create: vi.fn() } }
})

afterEach(() => {
  cleanup()
  vi.mocked(projectApi.create).mockReset()
})

it('submits create mode without adoption-only fields and never echoes a token', async () => {
  vi.mocked(projectApi.create).mockResolvedValue({ id: 'p1' } as Awaited<ReturnType<typeof projectApi.create>>)
  const onCreated = vi.fn()
  const user = userEvent.setup()
  render(<CreateProjectDialog open onOpenChange={vi.fn()} onCreated={onCreated} />, { wrapper: ProjectQueryWrapper })

  await user.type(screen.getByLabelText('Project ID'), 'p1')
  await user.type(screen.getByLabelText('Display name'), 'Project One')
  await user.click(screen.getByRole('button', { name: 'Create project' }))

  await waitFor(() => expect(projectApi.create).toHaveBeenCalledWith(expect.objectContaining({
    id: 'p1', name: 'Project One', provision_mode: 'create',
  })))
  expect(vi.mocked(projectApi.create).mock.calls[0][0]).not.toHaveProperty('knowledge_root')
  expect(onCreated).toHaveBeenCalled()
})

it('requires all role groups and sends knowledge root when adopting', async () => {
  const user = userEvent.setup()
  render(<CreateProjectDialog open onOpenChange={vi.fn()} onCreated={vi.fn()} />, { wrapper: ProjectQueryWrapper })
  await user.click(screen.getByRole('button', { name: 'Adopt existing' }))
  await user.click(screen.getByLabelText('Project ID'))
  await user.paste('existing')
  await user.click(screen.getByLabelText('Display name'))
  await user.paste('Existing')
  await user.click(screen.getByLabelText('Knowledge root'))
  await user.paste('viking://resources/projects/existing')
  for (const [label, value] of [
    ['Developer group', 'dev-group'],
    ['PM group', 'pm-group'],
    ['Engineering group', 'eng-group'],
    ['Sales group', 'sales-group'],
  ] as const) {
    await user.click(screen.getByLabelText(label))
    await user.paste(value)
  }
  await user.click(screen.getByRole('button', { name: 'Adopt project' }))
  await waitFor(() => expect(projectApi.create).toHaveBeenCalledWith(expect.objectContaining({
    provision_mode: 'adopt',
    knowledge_root: 'viking://resources/projects/existing',
    role_groups: {
      dev: 'dev-group',
      pm: 'pm-group',
      eng: 'eng-group',
      sales: 'sales-group',
    },
  })))
})
