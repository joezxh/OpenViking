import { Button } from '#/shared/ui/button'
import { Input } from '#/shared/ui/input'
import { Label } from '#/shared/ui/label'
import { Textarea } from '#/shared/ui/textarea'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ChevronRightIcon, FolderIcon, FolderOpenIcon, PlusIcon } from 'lucide-react'
import { useId, useState } from 'react'
import { toast } from 'sonner'
import { projectApi } from '../api'
import type { Project, ProjectModule } from '../api'
import { canManageProject, moduleChildren } from '../lib/project-access'
import { ProjectEmpty, ProjectError, ProjectLoading } from './project-ui'

export function ModuleTree({
  project,
  modules,
  isPending,
  error,
  onRetry,
  canAdministrate,
  queryKey,
  onSelectModule,
  selectedModuleId,
}: {
  project: Project
  modules: ProjectModule[] | undefined
  isPending?: boolean
  error?: unknown
  onRetry?: () => void
  canAdministrate: boolean
  queryKey: readonly unknown[]
  onSelectModule?: (moduleId: string) => void
  selectedModuleId?: string | null
}) {
  const { t } = useTranslation('projects')
  const canManage = canManageProject(project, canAdministrate)
  const [creating, setCreating] = useState(false)
  const visibleModules = modules ?? []
  return (
    <div className="grid gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {t('modules.count', { count: visibleModules.length })}
        </p>
        {canManage ? (
          <Button size="sm" variant="outline" onClick={() => setCreating(true)}>
            <PlusIcon />
            {t('modules.create')}
          </Button>
        ) : null}
      </div>
      {canManage && creating ? (
        <CreateModuleForm
          project={project}
          modules={visibleModules}
          queryKey={queryKey}
          onDone={() => setCreating(false)}
        />
      ) : null}
      {isPending ? <ProjectLoading /> : null}
      {error ? <ProjectError error={error} onRetry={onRetry} /> : null}
      {!isPending && !error && visibleModules.length === 0 ? (
        <ProjectEmpty title={t('modules.empty')} description={t('modules.emptyHint')} />
      ) : null}
      {!isPending && visibleModules.length > 0 ? (
        <div className="rounded-lg border p-2" role="tree" aria-label={t('modules.treeLabel')}>
          <ModuleNodes
            modules={visibleModules}
            parentId={null}
            depth={0}
            onSelectModule={onSelectModule}
            selectedModuleId={selectedModuleId}
          />
        </div>
      ) : null}
    </div>
  )
}

function ModuleNodes({
  modules,
  parentId,
  depth,
  onSelectModule,
  selectedModuleId,
}: {
  modules: ProjectModule[]
  parentId: string | null
  depth: number
  onSelectModule?: (moduleId: string) => void
  selectedModuleId?: string | null
}) {
  const children = moduleChildren(modules, parentId)
  return (
    <>
      {children.map((module) => {
        const descendants = moduleChildren(modules, module.module_id)
        const selected = selectedModuleId === module.module_id
        return (
          <div key={module.module_id} role="treeitem" aria-selected={selected} aria-expanded={descendants.length ? true : undefined}>
            <div
              className={`flex min-h-9 items-center gap-1 rounded-md px-2 py-1 text-sm hover:bg-muted ${selected ? 'bg-muted font-medium' : ''}`}
              style={{ paddingLeft: `${8 + depth * 18}px` }}
            >
              {descendants.length ? (
                <ChevronRightIcon className="size-3.5 shrink-0 rotate-90 text-muted-foreground" />
              ) : (
                <span className="size-3.5 shrink-0" />
              )}
              {descendants.length ? (
                <FolderOpenIcon className="size-4 shrink-0 text-muted-foreground" />
              ) : (
                <FolderIcon className="size-4 shrink-0 text-muted-foreground" />
              )}
              {onSelectModule ? (
                <button
                  type="button"
                  className="min-w-0 flex-1 truncate text-left outline-none focus-visible:underline"
                  onClick={() => onSelectModule(module.module_id)}
                  title={module.path || module.name}
                >
                  {module.name}
                  {module.path ? (
                    <span className="ml-2 hidden font-mono text-xs text-muted-foreground md:inline">
                      {module.path}
                    </span>
                  ) : null}
                </button>
              ) : (
                <span className="min-w-0 flex-1 truncate" title={module.path || module.name}>
                  {module.name}
                  {module.path ? (
                    <span className="ml-2 hidden font-mono text-xs text-muted-foreground md:inline">
                      {module.path}
                    </span>
                  ) : null}
                </span>
              )}
              {typeof module.knowledge_count === 'number' ? (
                <span className="shrink-0 text-xs text-muted-foreground">
                  {module.knowledge_count}
                </span>
              ) : null}
              {typeof module.session_count === 'number' ? (
                <span className="shrink-0 text-xs text-muted-foreground">
                  {module.session_count}
                </span>
              ) : null}
            </div>
            {module.description ? (
              <p className="pb-1 text-xs text-muted-foreground" style={{ paddingLeft: `${44 + depth * 18}px` }}>
                {module.description}
              </p>
            ) : null}
            <ModuleNodes
              modules={modules}
              parentId={module.module_id}
              depth={depth + 1}
              onSelectModule={onSelectModule}
              selectedModuleId={selectedModuleId}
            />
          </div>
        )
      })}
    </>
  )
}

function CreateModuleForm({
  project,
  modules,
  queryKey,
  onDone,
}: {
  project: Project
  modules: ProjectModule[]
  queryKey: readonly unknown[]
  onDone: () => void
}) {
  const { t } = useTranslation('projects')
  const queryClient = useQueryClient()
  const nameId = useId()
  const pathId = useId()
  const descriptionId = useId()
  const parentId = useId()
  const [name, setName] = useState('')
  const [path, setPath] = useState('')
  const [description, setDescription] = useState('')
  const [parent, setParent] = useState('')
  const create = useMutation({
    mutationFn: () =>
      projectApi.createModule(project.id, {
        name: name.trim(),
        path: path.trim(),
        description: description.trim(),
        parent_id: parent || null,
      }),
    onSuccess: async () => {
      toast.success(t('modules.created'))
      await queryClient.invalidateQueries({ queryKey: [...queryKey, 'modules'] })
      await queryClient.invalidateQueries({ queryKey: [...queryKey, 'detail'] })
      onDone()
    },
  })
  return (
    <form
      className="grid gap-3 rounded-lg border bg-muted/30 p-3"
      onSubmit={(event) => {
        event.preventDefault()
        if (name.trim() && path.trim()) create.mutate()
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor={nameId}>{t('modules.name')}</Label>
          <Input id={nameId} value={name} onChange={(event) => setName(event.target.value)} required />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={pathId}>{t('modules.path')}</Label>
          <Input
            id={pathId}
            value={path}
            onChange={(event) => setPath(event.target.value)}
            required
            className="font-mono text-xs"
            placeholder={t('modules.pathPlaceholder')}
          />
        </div>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor={parentId}>{t('modules.parent')}</Label>
        <select
          id={parentId}
          className="h-9 rounded-md border border-input bg-background px-2 text-sm"
          value={parent}
          onChange={(event) => setParent(event.target.value)}
        >
          <option value="">{t('modules.root')}</option>
          {modules.map((module) => (
            <option key={module.module_id} value={module.module_id} disabled={!module.is_leaf}>
              {module.path || module.name}
            </option>
          ))}
        </select>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor={descriptionId}>{t('modules.description')}</Label>
        <Textarea id={descriptionId} rows={2} value={description} onChange={(event) => setDescription(event.target.value)} />
      </div>
      {create.error ? <ProjectError error={create.error} /> : null}
      <div className="flex justify-end gap-2">
        <Button type="button" size="sm" variant="outline" onClick={onDone}>
          {t('actions.cancel')}
        </Button>
        <Button type="submit" size="sm" disabled={create.isPending || !name.trim() || !path.trim()}>
          {create.isPending ? t('actions.saving') : t('modules.create')}
        </Button>
      </div>
    </form>
  )
}
