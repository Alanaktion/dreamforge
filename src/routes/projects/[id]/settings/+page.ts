import { redirect } from '@sveltejs/kit';
import { load as get } from '$lib/api';
import type { CustomField } from '$lib/api/entities';
import type { Invite, Member, ProjectAccess } from '$lib/api/types';
import type { Backup } from '$lib/api/transfer';
import type { GitStatus } from '$lib/api/git';
import type { WebdavStatus } from '$lib/api/webdav';
import type { WritingProgress } from '$lib/types';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch, params, parent }) => {
  const { user } = await parent();
  if (!user) redirect(302, '/login');
  const base = `/api/projects/${params.id}`;
  const { project, role } = await get<ProjectAccess>(base, fetch);
  const owner = role === 'owner';
  const [members, invites, backups, git, webdav, customFields, progress] = await Promise.all([
    owner ? get<Member[]>(`${base}/members`, fetch) : [],
    owner ? get<Invite[]>(`${base}/invites`, fetch) : [],
    owner
      ? get<{ backups: Backup[]; enabled: boolean }>(`${base}/backups`, fetch)
      : { backups: [], enabled: false },
    owner ? get<GitStatus>(`${base}/git`, fetch) : null,
    owner ? get<WebdavStatus>(`${base}/webdav`, fetch) : null,
    get<CustomField[]>(`${base}/fields`, fetch),
    get<WritingProgress>(`${base}/writing`, fetch)
  ]);
  return {
    project,
    role,
    members,
    invites,
    customFields,
    backups: backups.backups,
    backupEnabled: backups.enabled,
    git,
    webdav,
    dailyGoal: progress.dailyGoal
  };
};
