import { Button } from '#/shared/ui/button'
import { Checkbox } from '#/shared/ui/checkbox'
import { Input } from '#/shared/ui/input'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '#/shared/ui/table'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Trash2Icon, UserPlusIcon } from 'lucide-react'
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { toast } from 'sonner'
import { listItems, projectApi } from '../api'
import type { Project, ProjectMember, ProjectRole } from '../api'
import { toggleRole } from '../lib/project-access'
import { ProjectEmpty, ProjectError, ProjectLoading, RoleBadges } from './project-ui'

const ROLES: ProjectRole[] = ['dev', 'pm', 'eng', 'sales']

export function MembersEditor({
  project,
  canManage,
  queryKey,
}: {
  project: Project
  canManage: boolean
  queryKey: readonly unknown[]
}) {
  const { t } = useTranslation('projects')
  const queryClient = useQueryClient()
  const [userId, setUserId] = useState('')
  const [draftRoles, setDraftRoles] = useState<ProjectRole[]>(['dev'])
  const [editingUser, setEditingUser] = useState<string | null>(null)
  const [editRoles, setEditRoles] = useState<ProjectRole[]>([])
  const inputId = useId()
  const members = useQuery({
    queryKey: [...queryKey, 'members', project.id],
    queryFn: () => projectApi.members(project.id),
    enabled: canManage,
    retry: false,
  })
  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: [...queryKey, 'members', project.id] })
  const update = useMutation({
    mutationFn: ({ member, roles }: { member: ProjectMember; roles: ProjectRole[] }) =>
      projectApi.setMemberRoles(project.id, member.user_id, roles),
    onSuccess: async () => {
      toast.success(t('members.saved'))
      setEditingUser(null)
      await invalidate()
    },
  })
  const remove = useMutation({
    mutationFn: (member: ProjectMember) =>
      projectApi.removeMember(project.id, member.user_id),
    onSuccess: async () => {
      toast.success(t('members.removed'))
      await invalidate()
    },
  })
  const add = useMutation({
    mutationFn: () => projectApi.setMemberRoles(project.id, userId.trim(), draftRoles),
    onSuccess: async () => {
      toast.success(t('members.saved'))
      setUserId('')
      setDraftRoles(['dev'])
      await invalidate()
    },
  })

  if (!canManage) {
    return (
      <div className="grid gap-3">
        <h2 className="text-base font-medium">{t('members.myRoles')}</h2>
        <RoleBadges roles={project.roles} />
        <p className="text-sm text-muted-foreground">{t('members.readOnlyHint')}</p>
      </div>
    )
  }
  if (members.isPending) return <ProjectLoading />
  if (members.isError) {
    return <ProjectError error={members.error} onRetry={() => void members.refetch()} />
  }
  const rows = listItems(members.data)
  return (
    <div className="grid gap-4">
      <form
        className="grid gap-3 rounded-lg border p-3 lg:grid-cols-[minmax(180px,1fr)_2fr_auto] lg:items-end"
        onSubmit={(event) => {
          event.preventDefault()
          if (userId.trim() && draftRoles.length) add.mutate()
        }}
      >
        <div className="grid gap-1.5">
          <label htmlFor={inputId} className="text-xs font-medium">
            {t('members.userId')}
          </label>
          <Input
            id={inputId}
            value={userId}
            onChange={(event) => setUserId(event.target.value)}
            autoComplete="off"
            placeholder={t('members.userIdPlaceholder')}
          />
        </div>
        <fieldset className="flex flex-wrap gap-3 pb-2">
          <legend className="sr-only">{t('members.roles')}</legend>
          {ROLES.map((role) => (
            <label key={role} className="flex items-center gap-1.5 text-sm">
              <Checkbox
                aria-label={t(`roles.${role}`)}
                checked={draftRoles.includes(role)}
                onCheckedChange={(checked) =>
                  setDraftRoles((current) => toggleRole(current, role, checked === true))
                }
              />
              {t(`roles.${role}`)}
            </label>
          ))}
        </fieldset>
        <Button type="submit" size="sm" disabled={!userId.trim() || !draftRoles.length || add.isPending}>
          <UserPlusIcon />
          {t('members.addOrUpdate')}
        </Button>
      </form>
      {add.error ? <ProjectError error={add.error} /> : null}
      {update.error ? <ProjectError error={update.error} /> : null}
      {remove.error ? <ProjectError error={remove.error} /> : null}
      {rows.length === 0 ? (
        <ProjectEmpty title={t('members.empty')} description={t('members.emptyHint')} />
      ) : (
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t('members.userId')}</TableHead>
                <TableHead>{t('members.roles')}</TableHead>
                <TableHead className="text-right">{t('members.actions')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((member) => {
                const editing = editingUser === member.user_id
                return (
                  <TableRow key={member.user_id}>
                    <TableCell className="font-mono text-xs">{member.user_id}</TableCell>
                    <TableCell>
                      {editing ? (
                        <fieldset className="flex flex-wrap gap-3">
                          <legend className="sr-only">{t('members.roles')}</legend>
                          {ROLES.map((role) => (
                            <label key={role} className="flex items-center gap-1.5 text-sm">
                              <Checkbox
                                aria-label={t(`roles.${role}`)}
                                checked={editRoles.includes(role)}
                                onCheckedChange={(checked) =>
                                  setEditRoles((current) =>
                                    toggleRole(current, role, checked === true),
                                  )
                                }
                              />
                              {t(`roles.${role}`)}
                            </label>
                          ))}
                        </fieldset>
                      ) : (
                        <RoleBadges roles={member.roles} />
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-1">
                        {editing ? (
                          <>
                            <Button
                              size="xs"
                              disabled={update.isPending}
                              onClick={() =>
                                update.mutate({ member, roles: editRoles })
                              }
                            >
                              {t('actions.save')}
                            </Button>
                            <Button
                              size="xs"
                              variant="outline"
                              onClick={() => setEditingUser(null)}
                            >
                              {t('actions.cancel')}
                            </Button>
                          </>
                        ) : (
                          <Button
                            size="xs"
                            variant="outline"
                            onClick={() => {
                              setEditingUser(member.user_id)
                              setEditRoles(member.roles)
                            }}
                          >
                            {t('members.editRoles')}
                          </Button>
                        )}
                        <Button
                          size="icon-xs"
                          variant="ghost"
                          aria-label={t('members.removeUser', { user: member.user_id })}
                          disabled={remove.isPending}
                          onClick={() => remove.mutate(member)}
                        >
                          <Trash2Icon />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                )
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  )
}
