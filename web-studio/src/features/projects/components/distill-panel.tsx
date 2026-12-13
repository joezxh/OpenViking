import { Badge } from '#/shared/ui/badge'
import { Button } from '#/shared/ui/button'
import { Checkbox } from '#/shared/ui/checkbox'
import { Input } from '#/shared/ui/input'
import { Label } from '#/shared/ui/label'
import { Textarea } from '#/shared/ui/textarea'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCwIcon, SparklesIcon } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { listItems, projectApi } from '../api'
import type {
  DistillCandidate,
  Project,
  ProjectModule,
  ProjectSession,
} from '../api'
import {
  canReadTechnical,
  canWriteArea,
  isDistillBusy,
  isDistillEditable,
} from '../lib/project-access'
import { ProjectEmpty, ProjectError, ProjectLoading } from './project-ui'

function newIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `distill-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export function DistillPanel({
  project,
  modules,
  selectedModuleId,
  queryKey,
}: {
  project: Project
  modules: ProjectModule[]
  selectedModuleId?: string | null
  queryKey: readonly unknown[]
}) {
  const { t } = useTranslation('projects')
  const queryClient = useQueryClient()
  const sessionModuleId = useId()
  const areaId = useId()
  const instructionsId = useId()
  const [moduleId, setModuleId] = useState(selectedModuleId ?? project.default_module_id)
  const [area, setArea] = useState('team')
  const [instructions, setInstructions] = useState('')
  const [selectedSessions, setSelectedSessions] = useState<string[]>([])
  const [taskId, setTaskId] = useState<string | null>(null)
  const [drafts, setDrafts] = useState<DistillCandidate[]>([])
  const canUseTechnical = canReadTechnical(project)
  const areas = (['team', 'tech', 'public'] as const).filter((value) =>
    canWriteArea(project, value),
  )
  const canDistill = canUseTechnical && project.status === 'active' && areas.length > 0

  useEffect(() => {
    if (selectedModuleId) setModuleId(selectedModuleId)
  }, [selectedModuleId])
  useEffect(() => {
    if (!areas.includes(area as (typeof areas)[number]) && areas[0]) {
      setArea(areas[0])
    }
  }, [area, areas, project.id, project.status, project.permissions.writable_areas])

  const sessions = useQuery({
    queryKey: [...queryKey, 'project-sessions', project.id],
    queryFn: () => projectApi.projectSessions(project.id, { limit: 200 }),
    enabled: canDistill,
    retry: false,
  })
  const task = useQuery({
    queryKey: [...queryKey, 'distill', taskId],
    queryFn: () => projectApi.getDistill(taskId!),
    enabled: Boolean(taskId),
    retry: false,
    refetchInterval: (query) => {
      const status = query.state.data?.status
      return status && isDistillBusy(status) ? 2500 : false
    },
  })
  const hydratedTask = useRef<string | null>(null)
  const taskStatus = task.data?.status
  const hydrationKey = taskId && taskStatus ? `${taskId}:${taskStatus}` : null
  if (task.data?.candidates && hydrationKey && hydratedTask.current !== hydrationKey) {
    hydratedTask.current = hydrationKey
    setDrafts(task.data.candidates)
  }

  const create = useMutation({
    mutationFn: () =>
      projectApi.createDistill(project.id, {
        kind: 'distill',
        session_ids: selectedSessions,
        module_id: moduleId,
        area,
        instructions: instructions.trim() || undefined,
        idempotency_key: newIdempotencyKey(),
      }),
    onSuccess: (data) => {
      setTaskId(data.task_id)
      setDrafts(data.candidates)
      setSelectedSessions([])
      toast.success(t('distill.created'))
    },
  })
  const save = useMutation({
    mutationFn: () => projectApi.updateDistillDraft(taskId!, drafts),
    onSuccess: (data) => {
      setDrafts(data.candidates)
      toast.success(t('distill.saved'))
      void queryClient.invalidateQueries({ queryKey: [...queryKey, 'distill', taskId] })
    },
  })
  const publish = useMutation({
    mutationFn: async () => {
      if (task.data?.status === 'draft_ready' && drafts !== task.data.candidates) {
        await projectApi.updateDistillDraft(taskId!, drafts)
      }
      return projectApi.publishDistill(taskId!)
    },
    onSuccess: (data) => {
      setDrafts(data.candidates)
      toast.success(t('distill.published'))
      void queryClient.invalidateQueries({ queryKey: [...queryKey, 'distill', taskId] })
      void queryClient.invalidateQueries({ queryKey: [...queryKey, 'knowledge'] })
    },
  })

  const ownSessions = listItems(sessions.data).filter(
    (session: ProjectSession) => session.can_read_messages !== false,
  )

  if (!canDistill) {
    return <ProjectEmpty title={t('distill.unavailable')} description={t('distill.noPermission')} />
  }
  if (!moduleId && modules.length > 0) {
    return <ProjectEmpty title={t('distill.selectModule')} description={t('distill.moduleHint')} />
  }

  const current = task.data
  const editable = current ? isDistillEditable(current.status) : false
  const busy = current ? isDistillBusy(current.status) : false
  const failed = current?.status === 'failed'
  const taskError = current?.error ?? current?.error_message
  const publishedUris = current?.published_uris ?? []

  return (
    <div className="grid gap-5">
      <form
        className="grid gap-3 rounded-lg border p-3"
        onSubmit={(event) => {
          event.preventDefault()
          if (selectedSessions.length && moduleId) create.mutate()
        }}
      >
        <div className="flex items-center gap-2">
          <SparklesIcon className="size-4 text-muted-foreground" />
          <h2 className="font-medium">{t('distill.startTitle')}</h2>
        </div>
        <p className="text-sm text-muted-foreground">{t('distill.startHint')}</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid gap-1.5">
            <Label htmlFor={sessionModuleId}>{t('distill.targetModule')}</Label>
            <select
              id={sessionModuleId}
              className="h-9 rounded-md border border-input bg-background px-2 text-sm"
              value={moduleId}
              onChange={(event) => setModuleId(event.target.value)}
              required
            >
              <option value="">{t('distill.selectModulePlaceholder')}</option>
              {modules.map((module) => (
                <option key={module.module_id} value={module.module_id}>
                  {module.path || module.name}
                </option>
              ))}
            </select>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor={areaId}>{t('distill.area')}</Label>
            <select
              id={areaId}
              className="h-9 rounded-md border border-input bg-background px-2 text-sm"
              value={area}
              onChange={(event) => setArea(event.target.value)}
            >
              {areas.map((value) => (
                <option key={value} value={value}>{t(`areas.${value}`)}</option>
              ))}
            </select>
          </div>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={instructionsId}>{t('distill.instructions')}</Label>
          <Textarea
            id={instructionsId}
            rows={2}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            placeholder={t('distill.instructionsPlaceholder')}
          />
        </div>
        <div className="grid gap-2">
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium">{t('distill.ownSessions')}</span>
            <Button type="button" size="xs" variant="ghost" onClick={() => void sessions.refetch()}>
              <RefreshCwIcon />
              {t('actions.refresh')}
            </Button>
          </div>
          {sessions.isPending ? <ProjectLoading /> : null}
          {sessions.isError ? <ProjectError error={sessions.error} onRetry={() => void sessions.refetch()} /> : null}
          {!sessions.isPending && ownSessions.length === 0 ? (
            <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">
              {t('distill.noSessions')}
            </p>
          ) : null}
          <div className="grid max-h-56 gap-2 overflow-y-auto">
            {ownSessions.map((session) => (
              <div key={session.session_id} className="flex items-start gap-2 rounded-md border p-2 text-sm">
                <Checkbox
                  id={`${sessionModuleId}-session-${session.session_id}`}
                  className="mt-0.5"
                  checked={selectedSessions.includes(session.session_id)}
                  onCheckedChange={(checked) =>
                    setSelectedSessions((selected) =>
                      checked === true
                        ? [...new Set([...selected, session.session_id])]
                        : selected.filter((id) => id !== session.session_id),
                    )
                  }
                />
                <label
                  htmlFor={`${sessionModuleId}-session-${session.session_id}`}
                  className="min-w-0 cursor-pointer"
                >
                  <span className="block truncate">{session.title || session.session_id}</span>
                  <span className="block font-mono text-xs text-muted-foreground">
                    {session.module_id ? `${session.module_id} · ` : ''}
                    {session.last_message_at || session.mod_time || session.created_at || session.session_id}
                  </span>
                </label>
              </div>
            ))}
          </div>
        </div>
        {create.error ? <ProjectError error={create.error} /> : null}
        <Button type="submit" size="sm" className="w-fit" disabled={create.isPending || !selectedSessions.length || !moduleId}>
          {create.isPending ? t('distill.creating') : t('distill.create')}
        </Button>
      </form>

      {taskId ? (
        <section className="grid gap-3 rounded-lg border p-3" aria-label={t('distill.taskLabel')}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h2 className="font-medium">{t('distill.draftTitle')}</h2>
              {current ? <Badge variant="outline">{t(`distill.status.${current.status}`, { defaultValue: current.status })}</Badge> : null}
            </div>
            <Button size="xs" variant="ghost" onClick={() => void task.refetch()} disabled={task.isFetching}>
              <RefreshCwIcon />
              {t('actions.refresh')}
            </Button>
          </div>
          {task.isPending ? <ProjectLoading /> : null}
          {task.isError ? <ProjectError error={task.error} onRetry={() => void task.refetch()} /> : null}
          {failed && taskError ? <ProjectError error={taskError} /> : null}
          {busy ? <p className="text-sm text-muted-foreground">{t('distill.processing')}</p> : null}
          {current?.status === 'succeeded' ? (
            <p className="text-sm text-muted-foreground">
              {t('distill.publishedUris', { count: publishedUris.length })}
            </p>
          ) : null}
          {editable ? (
            <div className="grid gap-4">
              {drafts.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t('distill.emptyDraft')}</p>
              ) : null}
              {drafts.map((candidate, index) => (
                <DraftEditor
                  key={`${candidate.relative_path}-${index}`}
                  candidate={candidate}
                  modules={modules}
                  areas={areas}
                  onChange={(next) =>
                    setDrafts((items) => items.map((item, itemIndex) => itemIndex === index ? next : item))
                  }
                />
              ))}
            </div>
          ) : null}
          {current?.status === 'draft_ready' ? (
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" size="sm" onClick={() => save.mutate()} disabled={save.isPending || publish.isPending}>
                {save.isPending ? t('actions.saving') : t('distill.saveDraft')}
              </Button>
              <Button size="sm" onClick={() => publish.mutate()} disabled={publish.isPending || save.isPending || !drafts.length}>
                {publish.isPending ? t('distill.publishing') : t('distill.publish')}
              </Button>
            </div>
          ) : null}
          {save.error ? <ProjectError error={save.error} /> : null}
          {publish.error ? <ProjectError error={publish.error} /> : null}
        </section>
      ) : null}
    </div>
  )
}

function DraftEditor({
  candidate,
  modules,
  areas,
  onChange,
}: {
  candidate: DistillCandidate
  modules: ProjectModule[]
  areas: string[]
  onChange: (candidate: DistillCandidate) => void
}) {
  const { t } = useTranslation('projects')
  const titleId = useId()
  const pathId = useId()
  const moduleId = useId()
  const areaId = useId()
  const contentId = useId()
  return (
    <fieldset className="grid gap-3 rounded-lg border p-3">
      <legend className="px-1 text-sm font-medium">{candidate.title || candidate.relative_path}</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <Label htmlFor={titleId}>{t('distill.candidateTitle')}</Label>
          <Input id={titleId} value={candidate.title} onChange={(event) => onChange({ ...candidate, title: event.target.value })} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={pathId}>{t('distill.relativePath')}</Label>
          <Input id={pathId} value={candidate.relative_path} onChange={(event) => onChange({ ...candidate, relative_path: event.target.value })} className="font-mono text-xs" />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={moduleId}>{t('distill.targetModule')}</Label>
          <select
            id={moduleId}
            className="h-9 rounded-md border border-input bg-background px-2 text-sm"
            value={candidate.module_id}
            onChange={(event) => onChange({ ...candidate, module_id: event.target.value })}
          >
            {modules.map((module) => (
              <option key={module.module_id} value={module.module_id}>{module.path || module.name}</option>
            ))}
          </select>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor={areaId}>{t('distill.area')}</Label>
          <select
            id={areaId}
            className="h-9 rounded-md border border-input bg-background px-2 text-sm"
            value={candidate.area}
            onChange={(event) => onChange({ ...candidate, area: event.target.value })}
          >
            {areas.includes(candidate.area) ? null : <option value={candidate.area}>{candidate.area}</option>}
            {areas.map((value) => <option key={value} value={value}>{t(`areas.${value}`)}</option>)}
          </select>
        </div>
      </div>
      <div className="grid gap-1.5">
        <Label htmlFor={contentId}>{t('distill.content')}</Label>
        <Textarea id={contentId} rows={10} value={candidate.content} onChange={(event) => onChange({ ...candidate, content: event.target.value })} className="font-mono text-xs" />
      </div>
    </fieldset>
  )
}
