import { validateFilesystemSearch } from '#/shared/lib/filesystem-search'
import { FilesystemRoute } from '#/features/workbench/filesystem/page'
import { ProjectFilesystemEntry } from '#/features/projects/components/project-filesystem-entry'
import { StudioHeaderActions } from '#/shared/components/studio-header-actions'
import { createFileRoute } from '@tanstack/react-router'

export const Route = createFileRoute('/filesystem')({
  validateSearch: validateFilesystemSearch,
  component: FilesystemWithProjectEntry,
})

function FilesystemWithProjectEntry() {
  return (
    <>
      <StudioHeaderActions>
        <ProjectFilesystemEntry />
      </StudioHeaderActions>
      <FilesystemRoute />
    </>
  )
}
