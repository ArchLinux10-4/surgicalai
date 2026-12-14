/** Which folder "Continue in new chat" will open, decided before the click. */

export interface PlanFolder {
  id: string
  name: string
  available: boolean
}

interface RepoLike {
  id: string
  name: string
  removed?: boolean
  missing?: boolean
}

export type ContinueTarget =
  /** The plan's own folder is open: the new chat goes there. */
  | { kind: 'plan_folder'; name: string }
  /** The plan's own folder is gone. The backend refuses; do not offer the click. */
  | { kind: 'folder_unavailable'; name: string }
  /** An older plan with no saved folder: use the folder of the chat the user is in. */
  | { kind: 'active_chat_folder'; name: string; repositoryId: string }
  | { kind: 'none' }

export function continueTarget(
  folder: PlanFolder | null | undefined,
  activeRepositoryId: string | null | undefined,
  repositories: RepoLike[],
): ContinueTarget {
  if (folder && folder.id) {
    return folder.available
      ? { kind: 'plan_folder', name: folder.name || 'its folder' }
      : { kind: 'folder_unavailable', name: folder.name || 'its folder' }
  }
  const repo = activeRepositoryId
    ? repositories.find((r) => r.id === activeRepositoryId && !r.removed && !r.missing)
    : undefined
  if (repo) return { kind: 'active_chat_folder', name: repo.name, repositoryId: repo.id }
  return { kind: 'none' }
}

/** One sentence under the plan title, or '' when there is nothing to say. */
export function continueNote(target: ContinueTarget): string {
  switch (target.kind) {
    case 'plan_folder':
      return `The new chat opens in ${target.name}, the folder this plan was written for.`
    case 'folder_unavailable':
      return `This plan was written for ${target.name}, which is not open. Open that folder, then continue.`
    case 'active_chat_folder':
      return `This plan did not save its folder. The new chat opens in ${target.name}, the folder of your current chat.`
    default:
      return ''
  }
}
