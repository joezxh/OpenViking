import { ProjectDetailPage } from '#/features/projects/components/project-detail-page'
import { createFileRoute } from '@tanstack/react-router'

export const Route = createFileRoute('/projects/$projectId')({
  component: ProjectMemberRoute,
})

function ProjectMemberRoute() {
  const { projectId } = Route.useParams()
  return <ProjectDetailPage projectId={projectId} />
}
