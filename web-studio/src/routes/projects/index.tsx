import { ProjectListPage } from '#/features/projects/components/project-list-page'
import { createFileRoute } from '@tanstack/react-router'

export const Route = createFileRoute('/projects/')({
  component: ProjectListPage,
})
