import { Badge } from '#/shared/ui/badge'
import { Button } from '#/shared/ui/button'
import { Checkbox } from '#/shared/ui/checkbox'
import { Input } from '#/shared/ui/input'
import { Label } from '#/shared/ui/label'
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { knowledgeItems, projectApi } from '../api'
import type { KnowledgeHit, Project, ProjectModule } from '../api'
import { canReadTechnical } from '../lib/project-access'
import { ProjectEmpty, ProjectError, ProjectLoading } from './project-ui'

export function KnowledgeSearch({
  project,
  modules,
  initialModuleId,
  canAdministrate: _canAdministrate,
}: {
  project: Project
  modules: ProjectModule[]
  initialModuleId?: string | null
  canAdministrate: boolean
}) {
  const { t } = useTranslation('projects')
  const inputId = useId()
  const moduleId = useId()
  const [query, setQuery] = useState('')
  const [submittedQuery, setSubmittedQuery] = useState('')
  const [scope, setScope] = useState<'all' | 'project' | 'shared'>('all')
  const [selectedModule, setSelectedModule] = useState(initialModuleId ?? '')
  const [readContent, setReadContent] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [results, setResults] = useState<KnowledgeHit[] | null>(null)
  const technical = canReadTechnical(project)

  async function search(event?: React.FormEvent) {
    event?.preventDefault()
    const trimmed = query.trim()
    if (!trimmed || pending) return
    setPending(true)
    setError(null)
    setSubmittedQuery(trimmed)
    try {
      const data = await projectApi.searchKnowledge(project.id, {
        query: trimmed,
        scopes: scope === 'all' ? ['project', 'shared'] : [scope],
        module_id: selectedModule || null,
        read_content: readContent,
        limit: 30,
      })
      setResults(knowledgeItems(data))
    } catch (reason) {
      setError(reason)
      setResults(null)
    } finally {
      setPending(false)
    }
  }

  return (
    <div className="grid gap-4">
      <form className="grid gap-3 rounded-lg border p-3" onSubmit={(event) => void search(event)}>
        <div className="flex flex-col gap-2 sm:flex-row">
          <div className="grid flex-1 gap-1.5">
            <Label htmlFor={inputId} className="sr-only">{t('knowledge.searchLabel')}</Label>
            <Input
              id={inputId}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('knowledge.searchPlaceholder')}
              required
            />
          </div>
          <Button type="submit" disabled={pending || !query.trim()} className="sm:self-end">
            {pending ? t('actions.searching') : t('knowledge.search')}
          </Button>
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor={`${inputId}-scope`}>{t('knowledge.scope')}</Label>
            <select
              id={`${inputId}-scope`}
              className="h-9 min-w-32 rounded-md border border-input bg-background px-2 text-sm"
              value={scope}
              onChange={(event) => setScope(event.target.value as typeof scope)}
            >
              <option value="all">{t('knowledge.scopes.all')}</option>
              <option value="project">{t('knowledge.scopes.project')}</option>
              <option value="shared">{t('knowledge.scopes.shared')}</option>
            </select>
          </div>
          {technical ? (
            <div className="grid gap-1.5">
              <Label htmlFor={moduleId}>{t('knowledge.module')}</Label>
              <select
                id={moduleId}
                className="h-9 min-w-44 rounded-md border border-input bg-background px-2 text-sm"
                value={selectedModule}
                onChange={(event) => setSelectedModule(event.target.value)}
              >
                <option value="">{t('knowledge.allModules')}</option>
                {modules.map((module) => (
                  <option key={module.module_id} value={module.module_id}>
                    {module.path || module.name}
                  </option>
                ))}
              </select>
            </div>
          ) : null}
          <label className="flex h-9 items-center gap-2 text-sm">
            <Checkbox
              checked={readContent}
              onCheckedChange={(checked) => setReadContent(checked === true)}
            />
            {t('knowledge.readContent')}
          </label>
        </div>
      </form>
      {error ? <ProjectError error={error} onRetry={() => void search()} /> : null}
      {pending ? <ProjectLoading label={t('knowledge.searching')} /> : null}
      {!pending && !error && results === null ? (
        <ProjectEmpty title={t('knowledge.startTitle')} description={t('knowledge.startHint')} />
      ) : null}
      {!pending && !error && results?.length === 0 ? (
        <ProjectEmpty title={t('knowledge.empty')} description={t('knowledge.emptyHint', { query: submittedQuery })} />
      ) : null}
      {!pending && results && results.length > 0 ? (
        <div className="grid gap-3" aria-live="polite">
          <p className="text-sm text-muted-foreground">
            {t('knowledge.resultCount', { count: results.length })}
          </p>
          {results.map((hit, index) => (
            <KnowledgeResult
              key={`${hit.uri}-${index}`}
              hit={hit}
              technical={technical}
            />
          ))}
        </div>
      ) : null}
    </div>
  )
}

function KnowledgeResult({ hit, technical }: { hit: KnowledgeHit; technical: boolean }) {
  const { t } = useTranslation('projects')
  const isShared = hit.scope === 'shared'
  const tagValue = (key: string) =>
    hit.tags
      ?.find((tag) => tag.startsWith(`${key}=`))
      ?.slice(key.length + 1)
  const ownerProject = hit.owner_project_id ?? hit.project_id ?? tagValue('project')
  const ownerModule = hit.owner_module_id ?? hit.module_id ?? tagValue('module')
  const publisher = hit.published_by ?? hit.publisher
  const publishedAt = hit.published_at ?? hit.created_at
  return (
    <article className="grid gap-2 rounded-lg border p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={isShared ? 'default' : 'secondary'}>
          {isShared ? t('knowledge.scopes.shared') : t('knowledge.scopes.project')}
        </Badge>
        {hit.area ? <Badge variant="outline">{t(`areas.${hit.area}`, { defaultValue: hit.area })}</Badge> : null}
        {typeof hit.score === 'number' ? (
          <span className="text-xs text-muted-foreground">{t('knowledge.score', { score: hit.score.toFixed(3) })}</span>
        ) : null}
      </div>
      <h3 className="font-medium">{hit.title || hit.abstract || hit.uri}</h3>
      {hit.abstract && hit.title ? (
        <p className="line-clamp-3 text-sm text-muted-foreground">{hit.abstract}</p>
      ) : null}
      {hit.content ? (
        <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-md bg-muted p-3 text-sm">{hit.content}</pre>
      ) : null}
      <dl className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2">
        <div>
          <dt className="inline">{t('knowledge.attribution.ownerProject')}: </dt>
          <dd className="inline font-mono">{ownerProject || '—'}</dd>
        </div>
        {technical && ownerModule ? (
          <div>
            <dt className="inline">{t('knowledge.attribution.module')}: </dt>
            <dd className="inline font-mono">{ownerModule}</dd>
          </div>
        ) : null}
        {technical ? (
          <div className="min-w-0 sm:col-span-2">
            <dt className="inline">{t('knowledge.attribution.uri')}: </dt>
            <dd className="inline break-all font-mono">{hit.uri}</dd>
          </div>
        ) : null}
        {hit.source_session_id ? (
          <div>
            <dt className="inline">{t('knowledge.attribution.session')}: </dt>
            <dd className="inline font-mono">{hit.source_session_id}</dd>
          </div>
        ) : null}
        {publisher ? (
          <div>
            <dt className="inline">{t('knowledge.attribution.publisher')}: </dt>
            <dd className="inline">{publisher}</dd>
          </div>
        ) : null}
        {publishedAt ? (
          <div>
            <dt className="inline">{t('knowledge.attribution.publishedAt')}: </dt>
            <dd className="inline">{publishedAt}</dd>
          </div>
        ) : null}
      </dl>
    </article>
  )
}
