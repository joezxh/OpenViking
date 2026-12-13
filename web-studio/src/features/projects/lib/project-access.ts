import type { Project, ProjectRole } from '../api'

const ROLE_ORDER: ProjectRole[] = ['dev', 'pm', 'eng', 'sales']

export function canManageProject(
  project: Pick<Project, 'permissions'> | undefined,
  canAdministrate: boolean,
): boolean {
  return Boolean(
    canAdministrate && project?.permissions.can_manage,
  )
}

export function canReadTechnical(
  project: Pick<Project, 'permissions'> | undefined,
): boolean {
  return Boolean(project?.permissions.can_read_technical)
}

export function canWriteArea(
  project: Pick<Project, 'permissions' | 'status'> | undefined,
  area: 'team' | 'tech' | 'public',
): boolean {
  return Boolean(
    project?.status === 'active' &&
      project.permissions.writable_areas.includes(area),
  )
}

export function visibleRoles(roles: ProjectRole[] | undefined): ProjectRole[] {
  const selected = new Set(roles ?? [])
  return ROLE_ORDER.filter((role) => selected.has(role))
}

export function toggleRole(
  roles: ProjectRole[],
  role: ProjectRole,
  checked: boolean,
): ProjectRole[] {
  const next = new Set(roles)
  if (checked) next.add(role)
  else next.delete(role)
  return visibleRoles([...next])
}

export function projectTitle(project: Project | undefined): string {
  return project?.name || project?.id || ''
}

export function formatProjectDate(
  value: string | null | undefined,
  language: string,
): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return new Intl.DateTimeFormat(language, {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(date)
}

export function shortCommit(value: string | null | undefined): string {
  return value ? value.slice(0, 12) : '—'
}

export function moduleChildren<T extends { parent_id: string | null }>(
  modules: T[],
  parentId: string | null,
): T[] {
  return modules
    .filter((module) => module.parent_id === parentId)
    .sort((a, b) => {
      const left = 'sort_order' in a ? Number(a.sort_order) : 0
      const right = 'sort_order' in b ? Number(b.sort_order) : 0
      return left - right
    })
}

export function moduleDescendantIds(
  modules: Array<{ module_id: string; parent_id: string | null }>,
  rootId: string,
): Set<string> {
  const ids = new Set<string>([rootId])
  let changed = true
  while (changed) {
    changed = false
    for (const module of modules) {
      if (module.parent_id && ids.has(module.parent_id) && !ids.has(module.module_id)) {
        ids.add(module.module_id)
        changed = true
      }
    }
  }
  return ids
}

export function isDistillEditable(status: string): boolean {
  return status === 'draft_ready'
}

export function isDistillBusy(status: string): boolean {
  return status === 'queued' || status === 'running' || status === 'publishing'
}
