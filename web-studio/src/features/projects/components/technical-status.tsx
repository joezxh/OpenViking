import { Badge } from '#/shared/ui/badge'
import { Button } from '#/shared/ui/button'
import { useQuery } from '@tanstack/react-query'
import { GitBranchIcon, RefreshCwIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { isProjectFeatureUnavailable, listItems, projectApi } from '../api'
import type { ManifestFile, Project } from '../api'
import { canManageProject, shortCommit } from '../lib/project-access'
import { ProjectError, ProjectLoading, KeyValue } from './project-ui'

export function TechnicalStatus({
  project,
  canAdministrate,
  queryKey,
}: {
  project: Project
  canAdministrate: boolean
  queryKey: readonly unknown[]
}) {
  const { t } = useTranslation('projects')
  const canManage = canManageProject(project, canAdministrate)
  const git = useQuery({
    queryKey: [...queryKey, 'git', project.id],
    queryFn: () => projectApi.gitStatus(project.id),
    retry: false,
  })
  const local = useQuery({
    queryKey: [...queryKey, 'manifests', 'local', project.id],
    queryFn: () => projectApi.localManifests(project.id, { limit: 5 }),
    retry: false,
  })
  const snapshots = listItems(local.data)
  const latest = snapshots.length > 0 ? snapshots[0] : null
  const snapshotId = latest?.snapshot_id
  const filesQuery = useQuery({
    queryKey: [...queryKey, 'manifests', 'files', project.id, snapshotId],
    queryFn: () => projectApi.manifestFiles(project.id, snapshotId!, { limit: 200 }),
    enabled: Boolean(snapshotId),
    retry: false,
  })
  const gitUnavailable = git.isError && isProjectFeatureUnavailable(git.error)
  const localUnavailable = local.isError && isProjectFeatureUnavailable(local.error)
  const filesUnavailable = filesQuery.isError && isProjectFeatureUnavailable(filesQuery.error)
  const files = filesQuery.data?.items ?? []
  const gitStatus = git.data ?? project.git

  async function syncGit(action: 'clone' | 'pull') {
    if (action === 'clone') await projectApi.cloneGit(project.id)
    else await projectApi.pullGit(project.id)
    await git.refetch()
  }

  return (
    <div className="grid gap-5 lg:grid-cols-2">
      <section className="grid content-start gap-3 rounded-lg border p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 font-medium">
            <GitBranchIcon className="size-4" />
            {t('technical.gitTitle')}
          </h2>
          <Button size="xs" variant="ghost" onClick={() => void git.refetch()} disabled={git.isFetching}>
            <RefreshCwIcon />
            {t('actions.refresh')}
          </Button>
        </div>
        {git.isPending ? <ProjectLoading /> : null}
        {git.isError && !git.data && !gitUnavailable ? (
          <ProjectError error={git.error} onRetry={() => void git.refetch()} />
        ) : null}
        {gitUnavailable && !gitStatus ? (
          <p className="text-sm text-muted-foreground">{t('technical.endpointUnavailable')}</p>
        ) : null}
        {gitStatus ? (
          <dl className="grid grid-cols-2 gap-4">
            <KeyValue label={t('technical.gitStatus')}>
              <Badge variant="outline">{gitStatus.status || '—'}</Badge>
            </KeyValue>
            <KeyValue label={t('technical.branch')} mono>{gitStatus.branch}</KeyValue>
            <KeyValue label={t('technical.commit')} mono>{shortCommit(gitStatus.commit_sha)}</KeyValue>
            <KeyValue label={t('technical.lastSynced')}>{gitStatus.last_synced_at || '—'}</KeyValue>
            {gitStatus.last_error ? (
              <div className="col-span-2 text-sm text-destructive">{gitStatus.last_error}</div>
            ) : null}
          </dl>
        ) : null}
        {canManage && project.status === 'active' ? (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => void syncGit('clone')}>
              {t('technical.clone')}
            </Button>
            <Button size="sm" variant="outline" onClick={() => void syncGit('pull')}>
              {t('technical.pull')}
            </Button>
          </div>
        ) : null}
      </section>

      <section className="grid content-start gap-3 rounded-lg border p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-medium">{t('technical.localManifestTitle')}</h2>
          <Button size="xs" variant="ghost" onClick={() => void local.refetch()} disabled={local.isFetching}>
            <RefreshCwIcon />
            {t('actions.refresh')}
          </Button>
        </div>
        {local.isPending ? <ProjectLoading /> : null}
        {local.isError && !localUnavailable ? (
          <ProjectError error={local.error} onRetry={() => void local.refetch()} />
        ) : null}
        {filesQuery.isError && !filesUnavailable ? (
          <ProjectError error={filesQuery.error} onRetry={() => void filesQuery.refetch()} />
        ) : null}
        {localUnavailable ? (
          <p className="text-sm text-muted-foreground">{t('technical.endpointUnavailable')}</p>
        ) : null}
        {!local.isPending && !local.isError && snapshots.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t('technical.localManifestEmpty')}</p>
        ) : null}
        {latest ? (
          <>
            <dl className="grid grid-cols-2 gap-4">
              <KeyValue label={t('technical.snapshot')} mono>{latest.snapshot_id ?? latest.id}</KeyValue>
              <KeyValue label={t('technical.source')}>{latest.source}</KeyValue>
              <KeyValue label={t('technical.branch')} mono>{latest.branch}</KeyValue>
              <KeyValue label={t('technical.head')} mono>{shortCommit(latest.head_sha ?? latest.commit_sha)}</KeyValue>
              <KeyValue label={t('technical.files')}>{latest.file_count ?? files.length}</KeyValue>
              <KeyValue label={t('technical.dirty')}>
                {latest.dirty === undefined ? '—' : latest.dirty ? t('common.yes') : t('common.no')}
              </KeyValue>
            </dl>
            {filesQuery.isPending ? <ProjectLoading /> : null}
            {filesUnavailable ? (
              <p className="text-sm text-muted-foreground">{t('technical.fileEndpointUnavailable')}</p>
            ) : null}
            {files.length ? (
              <div className="max-h-64 overflow-auto rounded-md border">
                <table className="w-full text-left text-xs">
                  <thead className="bg-muted text-muted-foreground">
                    <tr>
                      <th className="p-2 font-medium">{t('technical.path')}</th>
                      <th className="p-2 font-medium">{t('technical.size')}</th>
                      <th className="p-2 font-medium">{t('technical.status')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {files.slice(0, 100).map((file) => (
                      <ManifestRow key={file.path} file={file} />
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </>
        ) : null}
      </section>
    </div>
  )
}

function ManifestRow({ file }: { file: ManifestFile }) {
  return (
    <tr className="border-t">
      <td className="max-w-0 break-all p-2 font-mono">{file.old_path ? `${file.old_path} → ` : ''}{file.path}</td>
      <td className="whitespace-nowrap p-2 text-muted-foreground">{file.size ?? '—'}</td>
      <td className="whitespace-nowrap p-2 text-muted-foreground">{file.status ?? file.type ?? '—'}</td>
    </tr>
  )
}
