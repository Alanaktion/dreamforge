// Git sync for a project (backend/src/dreamforge_api/routers/git.py).
import { api } from '$lib/api';

export interface GitCommit {
  hash: string;
  author: string;
  date: string;
  message: string;
}

export interface GitStatus {
  available: boolean;
  configured: boolean;
  running: boolean;
  remoteUrl: string | null;
  branch: string;
  username: string | null;
  hasToken: boolean;
  autoCommitMinutes: number;
  autoSync: boolean;
  lfs: boolean;
  lfsAvailable: boolean;
  authorName: string;
  authorEmail: string;
  lastCommitAt: string | null;
  lastSyncAt: string | null;
  lastStatus: 'ok' | 'error' | 'conflict' | null;
  lastError: string | null;
  pendingChanges: number;
  /** Edits saved in git while an interrupted merge was repaired. */
  recoveredRefs: string[];
  history: GitCommit[];
}

export interface GitSettings {
  remoteUrl: string;
  branch: string;
  username: string;
  /** Leave out to keep the saved token; an empty string removes it. */
  token?: string;
  autoCommitMinutes: number;
  autoSync: boolean;
  /** Store images (and future attachments) in Git LFS. */
  lfs: boolean;
  authorName: string;
  authorEmail: string;
}

const gitPath = (projectId: string) => `/api/projects/${encodeURIComponent(projectId)}/git`;

export function getGitStatus(projectId: string, fetch?: typeof globalThis.fetch) {
  return api<GitStatus>(gitPath(projectId), { fetch });
}

export function saveGitSettings(projectId: string, settings: GitSettings) {
  return api(gitPath(projectId), { method: 'PUT', body: settings });
}

export function disconnectGit(projectId: string) {
  return api(gitPath(projectId), { method: 'DELETE' });
}

export function gitCommit(projectId: string, message: string) {
  return api<{ committed: boolean }>(`${gitPath(projectId)}/commit`, {
    method: 'POST',
    body: { message }
  });
}

export function gitSync(projectId: string, prefer?: 'ours' | 'theirs') {
  return api<{ committed: boolean; pulled: boolean; pushed: boolean }>(
    `${gitPath(projectId)}/sync`,
    { method: 'POST', body: prefer ? { prefer } : {} }
  );
}
