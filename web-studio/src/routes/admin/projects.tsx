import { ProjectListPage } from '#/features/projects/components/project-list-page'
import { createFileRoute } from '@tanstack/react-router'

export const Route = createFileRoute('/admin/projects')({
  component: () => <ProjectListPage management />,
})
