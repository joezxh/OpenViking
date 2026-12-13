import { Link } from '@tanstack/react-router'
import { ArrowLeftIcon, ArchiveIcon, ArchiveRestoreIcon } from 'lucide-react'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { listItems, projectApi } from '../api'
import { projectScopeKey, useProject, useProjectAccess, useProjectFeature, useProjectModules } from '../hooks/use-projects'
import { canManageProject, canReadTechnical } from '../lib/project-access'
import { DistillPanel } from './distill-panel'
import { KnowledgeSearch } from './knowledge-search'
import { MembersEditor } from './members-editor'
import { ModuleTree } from './module-tree'
import {
  KeyValue,
  ProjectDate,
  ProjectError,
  ProjectLoading,
  ProjectPageHeader,
  ProjectUnavailable,
  RoleBadges,
  StatusBadge,
  TechnicalHidden,
} from './project-ui'
import { TechnicalStatus } from './technical-status'
import { Button } from '#/shared/ui/button'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '#/shared/ui/alert-dialog'

type DetailTab = 'overview' | 'modules' | 'knowledge' | 'distill' | 'members' | 'technical'

const TABS: DetailTab[] = ['overview', 'modules', 'knowledge', 'distill', 'members', 'technical']

export function ProjectDetailPage({
  projectId,
  management = false,
}: {
  projectId: string
  management?: boolean
}) {
  const { t } = useTranslation('projects')
  const access = useProjectAccess()
  const feature = useProjectFeature()
  const projectQuery = useProject(feature.data?.enabled ? projectId : undefined)
  const modulesQuery = useProjectModules(feature.data?.enabled ? projectId : undefined)
  const [tab, setTab] = useState<DetailTab>('overview')
  const [moduleFilter, setModuleFilter] = useState<string | null>(null)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [archivePending, setArchivePending] = useState(false)
  const [actionError, setActionError] = useState<unknown>(null)

  if (feature.isPending) return <ProjectLoading label={t('states.checkingCapability')} />
  if (feature.unavailable || (feature.isSuccess && !feature.data.enabled)) {
    return <ProjectUnavailable unsupported={feature.unavailable} />
  }
  if (feature.isError) return <ProjectError error={feature.error} onRetry={() => void feature.refetch()} />
  if (projectQuery.isPending) return <ProjectLoading />
  if (projectQuery.isError) {
    return <ProjectError error={projectQuery.error} onRetry={() => void projectQuery.refetch()} />
  }

  const project = projectQuery.data
  const modules = listItems(modulesQuery.data)
  const technical = canReadTechnical(project)
  const canManage = canManageProject(project, access.canAdministrate)
  const backTo = management ? '/admin/projects' : '/projects'
  const queryKey = projectScopeKey(access.identityScopeKey, access.management)
  const visibleTabs = TABS.filter((value) => {
    if (value === 'technical') return technical
    if (value === 'modules') return technical
    if (value === 'distill') return technical
    return true
  })
  const activeTab = visibleTabs.includes(tab) ? tab : 'overview'

  async function archiveOrRestore() {
    setArchivePending(true)
    setActionError(null)
    try {
      if (project.status === 'archived') await projectApi.restore(project.id)
      else await projectApi.archive(project.id)
      toast.success(project.status === 'archived' ? t('actions.restored') : t('actions.archived'))
      setArchiveOpen(false)
      await projectQuery.refetch()
    } catch (error) {
      setActionError(error)
    } finally {
      setArchivePending(false)
    }
  }

  return (
    <div className="grid gap-6">
      <div>
        <Link to={backTo} className="inline-flex items-center gap-1 text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:underline">
          <ArrowLeftIcon className="size-3.5" />
          {t('detail.backToList')}
        </Link>
      </div>
      <ProjectPageHeader
        title={<span className="flex flex-wrap items-center gap-2">{project.name}<StatusBadge status={project.status} /></span>}
        description={project.description || project.id}
        actions={
          canManage ? (
            <Button variant="outline" onClick={() => setArchiveOpen(true)} disabled={archivePending}>
              {project.status === 'archived' ? <ArchiveRestoreIcon /> : <ArchiveIcon />}
              {project.status === 'archived' ? t('actions.restore') : t('actions.archive')}
            </Button>
          ) : undefined
        }
      />
      {project.status === 'archived' ? (
        <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
          {t('detail.archivedReadonly')}
        </p>
      ) : null}
      {actionError ? <ProjectError error={actionError} /> : null}
      <div className="flex flex-wrap gap-1 border-b" role="tablist" aria-label={t('detail.tabsLabel')}>
        {visibleTabs.map((value) => (
          <button
            key={value}
            type="button"
            role="tab"
            aria-selected={activeTab === value}
            className={`rounded-t-md border-b-2 px-3 py-2 text-sm outline-none focus-visible:bg-muted ${activeTab === value ? 'border-foreground font-medium' : 'border-transparent text-muted-foreground'}`}
            onClick={() => setTab(value)}
          >
            {t(`tabs.${value}`)}
          </button>
        ))}
      </div>

      {activeTab === 'overview' ? (
        <div className="grid gap-5">
          <dl className="grid gap-4 rounded-lg border p-4 sm:grid-cols-2 lg:grid-cols-3">
            <KeyValue label={t('detail.projectId')} mono>{project.id}</KeyValue>
            {technical ? (
              <KeyValue label={t('detail.defaultModule')} mono>{project.default_module_id}</KeyValue>
            ) : null}
            <KeyValue label={t('detail.revision')}>{project.revision}</KeyValue>
            <KeyValue label={t('detail.createdAt')}><ProjectDate value={project.created_at} /></KeyValue>
            <KeyValue label={t('detail.updatedAt')}><ProjectDate value={project.updated_at} /></KeyValue>
            <div className="grid gap-1">
              <dt className="text-xs text-muted-foreground">{t('members.myRoles')}</dt>
              <dd><RoleBadges roles={project.roles} /></dd>
            </div>
            {technical ? (
              <>
                <KeyValue label={t('detail.knowledgeRoot')} mono>{project.knowledge_root}</KeyValue>
                {Object.entries(project.role_groups).map(([role, group]) => (
                  <KeyValue key={role} label={t(`roles.${role}Group`)} mono>{group}</KeyValue>
                ))}
              </>
            ) : null}
          </dl>
          {!technical ? <TechnicalHidden /> : null}
        </div>
      ) : null}

      {activeTab === 'modules' ? (
        technical ? (
          <ModuleTree
            project={project}
            modules={modules}
            isPending={modulesQuery.isPending}
            error={modulesQuery.error}
            onRetry={() => void modulesQuery.refetch()}
            canAdministrate={access.canAdministrate}
            queryKey={queryKey}
            selectedModuleId={moduleFilter}
            onSelectModule={(moduleId) => setModuleFilter((current) => current === moduleId ? null : moduleId)}
          />
        ) : <TechnicalHidden />
      ) : null}

      {activeTab === 'knowledge' ? (
        <KnowledgeSearch
          project={project}
          modules={modules}
          initialModuleId={moduleFilter}
          canAdministrate={access.canAdministrate}
        />
      ) : null}

      {activeTab === 'distill' && technical ? (
        <DistillPanel
          project={project}
          modules={modules}
          selectedModuleId={moduleFilter}
          queryKey={queryKey}
        />
      ) : null}

      {activeTab === 'members' ? (
        <MembersEditor project={project} canManage={canManage} queryKey={queryKey} />
      ) : null}

      {activeTab === 'technical' && technical ? (
        <TechnicalStatus project={project} canAdministrate={access.canAdministrate} queryKey={queryKey} />
      ) : null}

      <AlertDialog open={archiveOpen} onOpenChange={setArchiveOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {project.status === 'archived' ? t('actions.restoreConfirmTitle') : t('actions.archiveConfirmTitle')}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {project.status === 'archived' ? t('actions.restoreConfirmDescription') : t('actions.archiveConfirmDescription', { name: project.name })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={archivePending}>{t('actions.cancel')}</AlertDialogCancel>
            <AlertDialogAction
              variant={project.status === 'archived' ? 'default' : 'destructive'}
              disabled={archivePending}
              onClick={() => void archiveOrRestore()}
            >
              {archivePending ? t('actions.saving') : project.status === 'archived' ? t('actions.restore') : t('actions.archive')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
