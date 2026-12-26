import { redirect } from '@sveltejs/kit';
import { load as get } from '$lib/api';
import { getAppPasswords } from '$lib/api/webdav';
import type { User } from '$lib/api/types';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ fetch, parent }) => {
  const { user } = await parent();
  if (!user) redirect(303, '/login?next=/account');
  const account = await get<{ user: User; ownedProjects: string[] }>('/api/account', fetch);
  return {
    mustChangePassword: account.user.mustChangePassword,
    // Until a temporary password is replaced, the API refuses everything but the account.
    appPasswords: account.user.mustChangePassword ? null : await getAppPasswords(fetch),
    ownedProjects: account.ownedProjects
  };
};
