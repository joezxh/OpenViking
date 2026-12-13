import { Button } from '#/shared/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '#/shared/ui/dialog'
import { Input } from '#/shared/ui/input'
import { Label } from '#/shared/ui/label'
import { Textarea } from '#/shared/ui/textarea'
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { projectApi } from '../api'
import type { Project, ProjectRole } from '../api'
import { ProjectError } from './project-ui'

const ROLES: ProjectRole[] = ['dev', 'pm', 'eng', 'sales']
const PROVISION_MODES = [
  { value: 'create', labelKey: 'create.modes.create' },
  { value: 'adopt', labelKey: 'create.modes.adopt' },
] as const

export function CreateProjectDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated: (project: Project) => void | Promise<void>
}) {
  const { t } = useTranslation('projects')
  const idId = useId()
  const nameId = useId()
  const descriptionId = useId()
  const rootId = useId()
  const gitUrlId = useId()
  const gitBranchId = useId()
  const gitUserImageId = useId()
  const gitTokenId = useId()
  const [mode, setMode] = useState<'create' | 'adopt'>('create')
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [knowledgeRoot, setKnowledgeRoot] = useState('')
  const [groups, setGroups] = useState<Record<ProjectRole, string>>({
    dev: '',
    pm: '',
    eng: '',
    sales: '',
  })
  const [gitUrl, setGitUrl] = useState('')
  const [gitBranch, setGitBranch] = useState('main')
  const [gitUsername, setGitUsername] = useState('x-access-token')
  const [gitToken, setGitToken] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)

  function reset() {
    setMode('create')
    setId('')
    setName('')
    setDescription('')
    setKnowledgeRoot('')
    setGroups({ dev: '', pm: '', eng: '', sales: '' })
    setGitUrl('')
    setGitBranch('main')
    setGitUsername('x-access-token')
    setGitToken('')
    setError(null)
  }

  function close(next: boolean) {
    if (pending) return
    if (!next) reset()
    onOpenChange(next)
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!id.trim() || !name.trim() || pending) return
    setPending(true)
    setError(null)
    try {
      const roleGroups = Object.fromEntries(
        ROLES.map((role) => [role, groups[role].trim()]),
      ) as Record<ProjectRole, string>
      const project = await projectApi.create({
        id: id.trim(),
        name: name.trim(),
        description: description.trim(),
        provision_mode: mode,
        ...(mode === 'adopt'
          ? {
              knowledge_root: knowledgeRoot.trim() || undefined,
              role_groups: roleGroups,
            }
          : {}),
        ...(gitUrl.trim()
          ? {
              git_url: gitUrl.trim(),
              git_branch: gitBranch.trim() || 'main',
              ...(gitToken
                ? {
                    git_credentials: {
                      type: 'http_token' as const,
                      username: gitUsername.trim() || undefined,
                      token: gitToken,
                    },
                  }
                : {}),
            }
          : {}),
      })
      toast.success(t('create.success', { name: project.name }))
      reset()
      onOpenChange(false)
      await onCreated(project)
    } catch (reason) {
      setError(reason)
    } finally {
      setPending(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={close}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{t('create.title')}</DialogTitle>
          <DialogDescription>{t('create.description')}</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-2 gap-1 rounded-lg bg-muted p-1" role="group" aria-label={t('create.modeLabel')}>
          {PROVISION_MODES.map(({ value, labelKey }) => (
            <Button
              key={value}
              type="button"
              size="sm"
              variant={mode === value ? 'default' : 'ghost'}
              aria-pressed={mode === value}
              onClick={() => setMode(value)}
            >
              {t(labelKey)}
            </Button>
          ))}
        </div>
        <form className="grid gap-4" onSubmit={(event) => void submit(event)}>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="grid gap-1.5">
              <Label htmlFor={idId}>{t('create.projectId')}</Label>
              <Input
                id={idId}
                value={id}
                onChange={(event) => setId(event.target.value)}
                required
                maxLength={64}
                autoComplete="off"
                placeholder={t('create.projectIdPlaceholder')}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor={nameId}>{t('create.name')}</Label>
              <Input
                id={nameId}
                value={name}
                onChange={(event) => setName(event.target.value)}
                required
                maxLength={128}
              />
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor={descriptionId}>{t('create.descriptionLabel')}</Label>
            <Textarea
              id={descriptionId}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              rows={2}
              maxLength={4000}
            />
          </div>
          {mode === 'adopt' ? (
            <fieldset className="grid gap-3 rounded-lg border p-3">
              <legend className="px-1 text-sm font-medium">{t('create.adoptTitle')}</legend>
              <p className="text-xs text-muted-foreground">{t('create.adoptHint')}</p>
              <div className="grid gap-1.5">
                <Label htmlFor={rootId}>{t('create.knowledgeRoot')}</Label>
                <Input
                  id={rootId}
                  value={knowledgeRoot}
                  onChange={(event) => setKnowledgeRoot(event.target.value)}
                  placeholder={t('create.knowledgeRootPlaceholder')}
                  className="font-mono text-xs"
                />
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                {ROLES.map((role) => (
                  <div key={role} className="grid gap-1.5">
                    <Label htmlFor={`${idId}-${role}`}>{t(`roles.${role}Group`)}</Label>
                    <Input
                      id={`${idId}-${role}`}
                      value={groups[role]}
                      onChange={(event) =>
                        setGroups((current) => ({ ...current, [role]: event.target.value }))
                      }
                      required
                      autoComplete="off"
                    />
                  </div>
                ))}
              </div>
            </fieldset>
          ) : null}
          <fieldset className="grid gap-3 rounded-lg border p-3">
            <legend className="px-1 text-sm font-medium">{t('create.gitTitle')}</legend>
            <div className="grid gap-1.5">
              <Label htmlFor={gitUrlId}>{t('create.gitUrl')}</Label>
              <Input
                id={gitUrlId}
                value={gitUrl}
                onChange={(event) => setGitUrl(event.target.value)}
                type="url"
                placeholder={t('create.gitUrlPlaceholder')}
                autoComplete="off"
              />
              <p className="text-xs text-muted-foreground">{t('create.gitUrlHint')}</p>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor={gitBranchId}>{t('create.gitBranch')}</Label>
                <Input
                  id={gitBranchId}
                  value={gitBranch}
                  onChange={(event) => setGitBranch(event.target.value)}
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor={gitUserImageId}>{t('create.gitUsername')}</Label>
                <Input
                  id={gitUserImageId}
                  value={gitUsername}
                  onChange={(event) => setGitUsername(event.target.value)}
                  autoComplete="off"
                />
              </div>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor={gitTokenId}>{t('create.gitToken')}</Label>
              <Input
                id={gitTokenId}
                type="password"
                value={gitToken}
                onChange={(event) => setGitToken(event.target.value)}
                autoComplete="new-password"
              />
              <p className="text-xs text-muted-foreground">{t('create.gitTokenHint')}</p>
            </div>
          </fieldset>
          {error ? <ProjectError error={error} /> : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => close(false)} disabled={pending}>
              {t('actions.cancel')}
            </Button>
            <Button type="submit" disabled={pending || !id.trim() || !name.trim()}>
              {pending ? t('actions.saving') : t(`create.submit.${mode}`)}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
