import { Link, useNavigate } from '@tanstack/react-router'
import { ArrowRightIcon, FolderKanbanIcon, PlusIcon } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Project } from '../api'
import { listItems } from '../api'
import { useProjectAccess, useProjectFeature, useProjects } from '../hooks/use-projects'
import { canManageProject } from '../lib/project-access'
import { CreateProjectDialog } from './create-project-dialog'
import {
  ProjectDate,
  ProjectEmpty,
  ProjectError,
  ProjectLoading,
  ProjectPageHeader,
  ProjectUnavailable,
  RoleBadges,
  StatusBadge,
} from './project-ui'
import { Button } from '#/shared/ui/button'
import { Checkbox } from '#/shared/ui/checkbox'

export function ProjectListPage({ management = false }: { management?: boolean }) {
  const { t } = useTranslation('projects')
  const navigate = useNavigate()
  const feature = useProjectFeature()
  const access = useProjectAccess()
  const [includeArchived, setIncludeArchived] = useState(false)
  const [createOpen, setCreateOpen] = useState(false)
  const projects = useProjects({
    includeArchived,
    enabled: feature.data?.enabled === true,
  })
  const canAdministrate = access.canAdministrate && (!management || access.management)

  if (feature.isPending) {
    return <ProjectLoading label={t('states.checkingCapability')} />
  }
  if (feature.unavailable || (feature.isSuccess && !feature.data.enabled)) {
    return <ProjectUnavailable unsupported={feature.unavailable} />
  }
  if (feature.isError) {
    return <ProjectError error={feature.error} onRetry={() => void feature.refetch()} />
  }

  const rows = listItems(projects.data)
  const base = management ? '/admin/projects' : '/projects'
  const canCreate = canAdministrate

  async function openProject(project: Project) {
    await navigate({
      to: management ? '/admin/projects/$projectId' : '/projects/$projectId',
      params: { projectId: project.id },
    })
  }

  return (
    <div className="grid gap-6">
      <ProjectPageHeader
        title={management ? t('admin.title') : t('list.title')}
        description={management ? t('admin.description') : t('list.description')}
        actions={
          canCreate ? (
            <Button onClick={() => setCreateOpen(true)}>
              <PlusIcon />
              {t('create.button')}
            </Button>
          ) : undefined
        }
      />
      <label className="flex w-fit items-center gap-2 text-sm">
        <Checkbox
          checked={includeArchived}
          onCheckedChange={(checked) => setIncludeArchived(checked === true)}
        />
        {t('list.includeArchived')}
      </label>
      {projects.isPending ? <ProjectLoading /> : null}
      {projects.isError ? <ProjectError error={projects.error} onRetry={() => void projects.refetch()} /> : null}
      {!projects.isPending && !projects.isError && rows.length === 0 ? (
        <ProjectEmpty
          title={includeArchived ? t('list.emptyWithArchived') : t('list.empty')}
          description={t('list.emptyHint')}
          action={
            canCreate ? (
              <Button size="sm" onClick={() => setCreateOpen(true)}>
                <PlusIcon />
                {t('create.button')}
              </Button>
            ) : undefined
          }
        />
      ) : null}
      {!projects.isPending && rows.length > 0 ? (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {rows.map((project) => (
            <ProjectCard
              key={project.id}
              project={project}
              to={base}
              management={management}
              canAdministrate={canAdministrate}
              onOpen={() => void openProject(project)}
            />
          ))}
        </div>
      ) : null}
      {canCreate ? (
        <CreateProjectDialog
          open={createOpen}
          onOpenChange={setCreateOpen}
          onCreated={async (project) => {
            await projects.refetch()
            await openProject(project)
          }}
        />
      ) : null}
    </div>
  )
}

function ProjectCard({
  project,
  to,
  management,
  canAdministrate,
  onOpen,
}: {
  project: Project
  to: '/projects' | '/admin/projects'
  management: boolean
  canAdministrate: boolean
  onOpen: () => void
}) {
  const { t } = useTranslation('projects')
  const canManage = canManageProject(project, canAdministrate)
  return (
    <article className="group grid min-w-0 gap-3 rounded-xl border bg-card p-4 text-card-foreground transition-colors hover:border-foreground/20">
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-muted">
            <FolderKanbanIcon className="size-4" />
          </span>
          <div className="min-w-0">
            <h2 className="truncate font-medium">{project.name}</h2>
            <p className="truncate font-mono text-xs text-muted-foreground">{project.id}</p>
          </div>
        </div>
        <StatusBadge status={project.status} />
      </div>
      <p className="line-clamp-2 min-h-10 text-sm text-muted-foreground">
        {project.description || t('list.noDescription')}
      </p>
      <RoleBadges roles={project.roles} />
      <p className="text-xs text-muted-foreground">
        {t('list.updatedAt')}: <ProjectDate value={project.updated_at ?? project.created_at} />
      </p>
      <div className="flex items-center justify-between border-t pt-3">
        {canManage && management ? (
          <span className="text-xs text-muted-foreground">{t('list.manageAvailable')}</span>
        ) : <span />}
        <Link
          to={`${to}/$projectId`}
          params={{ projectId: project.id }}
          className="inline-flex items-center gap-1 text-sm font-medium outline-none focus-visible:underline"
          onClick={(event) => {
            // Keep test/programmatic navigation and link semantics intact while
            // allowing the page's navigate helper to own route transitions.
            if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
            event.preventDefault()
            onOpen()
          }}
        >
          {t('list.open')}
          <ArrowRightIcon className="size-3.5" />
        </Link>
      </div>
    </article>
  )
}
