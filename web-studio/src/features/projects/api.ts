import {
  getOvResult,
  normalizeOvClientError,
  ovClient,
} from '#/shared/api/ov-client'
import { AxiosHeaders } from 'axios'
import type { AxiosRequestConfig } from 'axios'

export type ProjectRole = 'dev' | 'pm' | 'eng' | 'sales'
export type ProjectStatus = 'active' | 'archived'
export type ProjectArea = 'team' | 'tech' | 'public'

export type ProjectPermissions = {
  can_manage: boolean
  can_read_technical: boolean
  writable_areas: ProjectArea[]
}

export type ProjectGit = {
  project_id?: string
  status: string
  branch: string
  commit_sha?: string | null
  head_sha?: string | null
  last_synced_at?: string | null
  last_error?: string | null
  credential_configured?: boolean
  revision?: number
}

export type ProjectGitConfig = {
  project_id: string
  git_url: string | null
  git_branch: string
  revision: number
  credential_configured: boolean
  credential_ref?: string | null
}

export type Project = {
  id: string
  name: string
  description: string
  status: ProjectStatus
  revision: number
  knowledge_root: string | null
  role_groups: Partial<Record<ProjectRole, string>>
  default_module_id: string | null
  git?: ProjectGit
  permissions: ProjectPermissions
  roles?: ProjectRole[]
  created_at?: string
  updated_at?: string
}

export type ProjectModule = {
  module_id: string
  project_id: string
  parent_id: string | null
  name: string
  path: string
  description: string
  sort_order: number
  is_leaf: boolean
  session_count?: number
  knowledge_count?: number
  revision: number
}

export type ProjectMember = {
  user_id: string
  roles: ProjectRole[]
}

export type KnowledgeAttribution = {
  scope: 'project' | 'shared'
  project_id?: string
  owner_project_id?: string
  module_id?: string | null
  owner_module_id?: string | null
  area?: string
  uri: string
  title?: string
  abstract?: string
  content?: string
  score?: number
  source_session_id?: string | null
  distill_task_id?: string | null
  publisher?: string
  published_by?: string
  published_at?: string
  created_at?: string
  tags?: string[]
}

export type KnowledgeHit = KnowledgeAttribution

export type DistillCandidate = {
  title: string
  content: string
  area: ProjectArea | string
  relative_path: string
  module_id: string
  tags?: string[]
  source_message_ids?: string[]
  selected?: boolean
}

export type DistillTaskStatus =
  | 'queued'
  | 'running'
  | 'draft_ready'
  | 'publishing'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'discarded'

export type DistillTask = {
  task_id: string
  project_id: string
  status: DistillTaskStatus
  kind: 'summarize' | 'distill'
  module_id: string
  area: string
  candidates: DistillCandidate[]
  published_uris?: string[]
  error?: string | null
  error_message?: string | null
  progress?: number
  version?: number
  requester_user_id?: string
  session_ids?: string[]
}

export type ManifestFile = {
  path: string
  old_path?: string | null
  type?: 'file' | 'directory' | 'symlink' | string
  size?: number
  status?: string | null
  language?: string | null
  blob_sha?: string | null
  content_sha256?: string | null
}

export type ManifestSnapshot = {
  snapshot_id?: string
  id?: string
  project_id?: string
  source?: 'git' | 'local' | string
  owner_user_id?: string | null
  workspace_id?: string | null
  branch?: string | null
  commit_sha?: string | null
  head_sha?: string | null
  dirty?: boolean
  status?: string
  file_count?: number
  created_at?: string
  completed_at?: string | null
  error_message?: string | null
}

export type ManifestFilesPage = {
  snapshot: ManifestSnapshot | null
  items: ManifestFile[]
  next_cursor?: string | null
}

export type ProjectSession = {
  session_id: string
  project_id?: string | null
  module_id?: string | null
  owner_user_id?: string | null
  created_at?: string | null
  updated_at?: string | null
  last_message_at?: string | null
  mod_time?: string | null
  title?: string | null
  uri?: string
  peer_id?: string | null
  can_read_messages?: boolean
}

export type ProjectConnection = {
  baseUrl?: string
  apiKey?: string
  adminApiKey?: string
  accountId?: string
  userId?: string
}

export type Page<T> = {
  items: T[]
  next_cursor?: string | null
}

export type Capabilities = {
  enabled: boolean
  api_version?: string
  features?: string[]
  limits?: Record<string, number>
}

export type CreateProjectInput = {
  id: string
  name: string
  description?: string
  provision_mode?: 'create' | 'adopt'
  knowledge_root?: string
  role_groups?: Partial<Record<ProjectRole, string>>
  git_url?: string
  git_branch?: string
  git_credentials?: {
    type: 'http_token'
    username?: string
    token: string
  }
}

export type CreateModuleInput = {
  name: string
  path: string
  parent_id?: string | null
  description?: string
}

export type SearchKnowledgeInput = {
  query: string
  scopes?: Array<'project' | 'shared'>
  module_id?: string | null
  areas?: string[]
  limit?: number
  score_threshold?: number
  read_content?: boolean
}

export type CreateDistillInput = {
  kind: 'summarize' | 'distill'
  session_ids: string[]
  module_id: string
  area?: string
  instructions?: string
  idempotency_key: string
}

export type GitTaskResult = {
  task_id?: string
  status?: string
}

export type LocalManifestInput = {
  workspace_id: string
  git_root_relative?: string
  branch?: string
  head_sha?: string
  dirty?: boolean
  manifest_hash?: string
  files: ManifestFile[]
  include_untracked?: boolean
}

export type SharedKnowledgeProvisionInput = {
  adopt_existing?: boolean
}

function request<T>(
  method: AxiosRequestConfig['method'],
  url: string,
  data?: unknown,
  params?: Record<string, unknown>,
  config: AxiosRequestConfig = {},
): Promise<T> {
  const headers = new AxiosHeaders(
    config.headers as ConstructorParameters<typeof AxiosHeaders>[0],
  )
  // The shared client only auto-selects admin keys for /admin and GET control
  // endpoints. Project mutations must not silently run as the selected User.
  if (ovClient.getOptions().credentialScope === 'control') {
    const adminKey = ovClient.getConnection().adminApiKey.trim()
    if (adminKey) headers.set('X-API-Key', adminKey)
  }
  return getOvResult<T>(
    ovClient.instance.request({
      ...config,
      headers,
      method,
      url: `/api/v1${url}`,
      data,
      params,
    }),
  )
}

export function isProjectFeatureUnavailable(error: unknown): boolean {
  const normalized = normalizeOvClientError(error)
  return normalized.statusCode === 404 || normalized.statusCode === 405
}

export const projectApi = {
  capabilities: () =>
    request<Capabilities>('GET', '/projects/capabilities'),

  list: (includeArchived = false, config?: AxiosRequestConfig) =>
    request<Page<Project> | Project[]>('GET', '/projects', undefined, {
      include_archived: includeArchived,
    }, config),

  get: (projectId: string, config?: AxiosRequestConfig) =>
    request<Project>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}`,
      undefined,
      undefined,
      config,
    ),

  create: (input: CreateProjectInput) =>
    request<Project>('POST', '/projects', input),

  update: (
    projectId: string,
    input: {
      name?: string
      description?: string
      revision: number
      git_branch?: string
    },
  ) =>
    request<Project>(
      'PATCH',
      `/projects/${encodeURIComponent(projectId)}`,
      input,
    ),

  archive: (projectId: string) =>
    request<Project>('DELETE', `/projects/${encodeURIComponent(projectId)}`),

  restore: (projectId: string) =>
    request<Project>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/restore`,
    ),

  context: (projectId: string) =>
    request<Record<string, unknown>>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/context`,
    ),

  members: (projectId: string, config?: AxiosRequestConfig) =>
    request<Page<ProjectMember> | ProjectMember[]>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/members`,
      undefined,
      undefined,
      config,
    ),

  setMemberRoles: (
    projectId: string,
    userId: string,
    roles: ProjectRole[],
  ) =>
    request<ProjectMember>(
      'PUT',
      `/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(userId)}`,
      { roles },
    ),

  removeMember: (projectId: string, userId: string) =>
    request<unknown>(
      'DELETE',
      `/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(userId)}`,
    ),

  modules: (projectId: string, config?: AxiosRequestConfig) =>
    request<ProjectModule[] | Page<ProjectModule>>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/modules/tree`,
      undefined,
      undefined,
      config,
    ),

  createModule: (projectId: string, input: CreateModuleInput) =>
    request<ProjectModule>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/modules`,
      input,
    ),

  updateModule: (
    projectId: string,
    moduleId: string,
    input: {
      name?: string
      description?: string
      sort_order?: number
      is_leaf?: boolean
      revision: number
    },
  ) =>
    request<ProjectModule>(
      'PATCH',
      `/projects/${encodeURIComponent(projectId)}/modules/${encodeURIComponent(moduleId)}`,
      input,
    ),

  moveModule: (
    projectId: string,
    moduleId: string,
    input: { parent_id?: string | null; path?: string; revision: number },
  ) =>
    request<ProjectModule>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/modules/${encodeURIComponent(moduleId)}/move`,
      input,
    ),

  deleteModule: (projectId: string, moduleId: string, revision: number) =>
    request<unknown>(
      'DELETE',
      `/projects/${encodeURIComponent(projectId)}/modules/${encodeURIComponent(moduleId)}`,
      undefined,
      { revision },
    ),

  searchKnowledge: (projectId: string, input: SearchKnowledgeInput) =>
    request<Page<KnowledgeHit> | KnowledgeHit[] | { results: KnowledgeHit[] }>(
      'POST',
      '/knowledge/search',
      { ...input, project_id: projectId },
    ),

  listKnowledge: (
    projectId: string,
    params?: {
      module_id?: string
      area?: string
      tags?: string[]
      limit?: number
      cursor?: string
    },
  ) =>
    request<Page<KnowledgeAttribution> | KnowledgeAttribution[]>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/knowledge`,
      undefined,
      params,
    ),

  publishKnowledge: (
    projectId: string,
    input: {
      module_id: string
      area: ProjectArea
      relative_path: string
      title?: string
      content: string
      tags?: string[]
      source_session_id?: string | null
      distill_task_id?: string | null
      conflict_strategy?: 'fail_if_exists' | 'update_existing'
      wait?: boolean
    },
  ) =>
    request<KnowledgeAttribution>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/knowledge`,
      input,
    ),

  provisionSharedKnowledge: (input: SharedKnowledgeProvisionInput = {}) =>
    request<unknown>('POST', '/knowledge/shared/provision', input),

  gitConfig: (projectId: string) =>
    request<ProjectGitConfig>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/git/config`,
    ),

  updateGitConfig: (
    projectId: string,
    input: {
      git_url?: string
      git_branch?: string
      git_credentials?: { type: 'http_token'; username?: string; token: string }
      revision: number
    },
  ) =>
    request<ProjectGitConfig>(
      'PATCH',
      `/projects/${encodeURIComponent(projectId)}/git/config`,
      input,
    ),

  gitStatus: (projectId: string) =>
    request<ProjectGit>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/git/status`,
    ),

  cloneGit: (projectId: string) =>
    request<GitTaskResult>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/git/clone`,
    ),

  pullGit: (projectId: string) =>
    request<GitTaskResult>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/git/pull`,
    ),

  gitManifests: (
    projectId: string,
    params?: {
      snapshot_id?: string
      path_prefix?: string
      cursor?: string
      limit?: number
    },
  ) =>
    request<ManifestFilesPage>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/manifests/git`,
      undefined,
      params,
    ),

  localManifests: (
    projectId: string,
    params?: {
      workspace_id?: string
      owner_user_id?: string
      cursor?: string
      limit?: number
    },
  ) =>
    request<Page<ManifestSnapshot> | ManifestSnapshot[]>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/manifests/local`,
      undefined,
      params,
    ),

  manifestFiles: (
    projectId: string,
    snapshotId: string,
    params?: { path_prefix?: string; cursor?: string; limit?: number },
  ) =>
    request<ManifestFilesPage>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/manifests/${encodeURIComponent(snapshotId)}/files`,
      undefined,
      params,
    ),

  uploadLocalManifest: (projectId: string, input: LocalManifestInput) =>
    request<ManifestSnapshot>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/manifests/local`,
      input,
    ),

  projectSessions: (
    projectId: string,
    params?: {
      module_id?: string
      owner_user_id?: string
      limit?: number
      cursor?: string
    },
    config?: AxiosRequestConfig,
  ) =>
    request<Page<ProjectSession> | ProjectSession[]>(
      'GET',
      `/projects/${encodeURIComponent(projectId)}/sessions`,
      undefined,
      params,
      config,
    ),

  ownSessions: () =>
    request<Page<ProjectSession> | ProjectSession[]>('GET', '/sessions'),

  createDistill: (projectId: string, input: CreateDistillInput) =>
    request<DistillTask>(
      'POST',
      `/projects/${encodeURIComponent(projectId)}/distill-tasks`,
      input,
      undefined,
      { headers: { 'Idempotency-Key': input.idempotency_key } },
    ),

  getDistill: (taskId: string) =>
    request<DistillTask>(
      'GET',
      `/distill-tasks/${encodeURIComponent(taskId)}`,
    ),

  cancelDistill: (taskId: string) =>
    request<DistillTask>(
      'POST',
      `/distill-tasks/${encodeURIComponent(taskId)}/cancel`,
    ),

  updateDistillDraft: (taskId: string, candidates: DistillCandidate[]) =>
    request<DistillTask>(
      'PUT',
      `/distill-tasks/${encodeURIComponent(taskId)}/draft`,
      { candidates },
    ),

  publishDistill: (taskId: string) =>
    request<DistillTask>(
      'POST',
      `/distill-tasks/${encodeURIComponent(taskId)}/publish`,
    ),
}

export function listItems<T>(value: Page<T> | T[] | undefined | null): T[] {
  if (!value) return []
  return Array.isArray(value) ? value : value.items
}

export function knowledgeItems(
  value: Page<KnowledgeHit> | KnowledgeHit[] | { results: KnowledgeHit[] },
): KnowledgeHit[] {
  if (Array.isArray(value)) return value
  if ('results' in value) return value.results
  return value.items
}

export function projectErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
