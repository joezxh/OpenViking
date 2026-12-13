import { ProjectDetailPage } from '#/features/projects/components/project-detail-page'
import { createFileRoute } from '@tanstack/react-router'

export const Route = createFileRoute('/admin/projects/$projectId')({
  component: ProjectAdminRoute,
})

function ProjectAdminRoute() {
  const { projectId } = Route.useParams()
  return <ProjectDetailPage projectId={projectId} management />
}
