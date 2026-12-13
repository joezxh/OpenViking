import { Link } from '@tanstack/react-router'
import { FolderKanbanIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useProjectFeature } from '../hooks/use-projects'
import { Button } from '#/shared/ui/button'

export function ProjectFilesystemEntry() {
  const { t } = useTranslation('projects')
  const feature = useProjectFeature()
  if (!feature.visible) return null
  return (
    <Button variant="outline" size="sm" render={<Link to="/projects" />}>
      <FolderKanbanIcon />
      {t('list.title')}
    </Button>
  )
}
