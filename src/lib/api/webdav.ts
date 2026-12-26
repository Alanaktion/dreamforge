// WebDAV access: app passwords (routers/account.py) and the project switch (routers/webdav.py).
import { api, load } from '$lib/api';

export interface AppPassword {
  id: string;
  name: string;
  createdAt: string;
  lastUsedAt: string | null;
}

export interface AppPasswordList {
  /** False when the server has WebDAV turned off. */
  available: boolean;
  passwords: AppPassword[];
}

export interface WebdavStatus {
  available: boolean;
  enabled: boolean;
  /** The project's folder name under /dav/. */
  folder: string;
}

const passwordsPath = '/api/account/app-passwords';

export function getAppPasswords(fetch: typeof globalThis.fetch) {
  return load<AppPasswordList>(passwordsPath, fetch);
}

export function createAppPassword(name: string, currentPassword: string) {
  return api<AppPassword & { password: string }>(passwordsPath, {
    method: 'POST',
    body: { name, currentPassword }
  });
}

export function revokeAppPassword(id: string) {
  return api(`${passwordsPath}/${encodeURIComponent(id)}`, { method: 'DELETE' });
}

export function setWebdavEnabled(projectId: string, enabled: boolean) {
  return api(`/api/projects/${encodeURIComponent(projectId)}/webdav`, {
    method: 'PUT',
    body: { enabled }
  });
}
