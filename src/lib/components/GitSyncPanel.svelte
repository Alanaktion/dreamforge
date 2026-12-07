<script lang="ts">
  import { untrack } from 'svelte';
  import { invalidateAll } from '$app/navigation';
  import { ApiError } from '$lib/api';
  import {
    disconnectGit,
    gitCommit,
    gitSync,
    saveGitSettings,
    type GitSettings,
    type GitStatus
  } from '$lib/api/git';
  import { Button } from '$lib/components/ui/button';
  import { Input } from '$lib/components/ui/input';
  import { Label } from '$lib/components/ui/label';
  import { GitBranch } from '@lucide/svelte';

  let { projectId, status }: { projectId: string; status: GitStatus } = $props();

  function formFrom(s: GitStatus): GitSettings {
    return {
      remoteUrl: s.remoteUrl ?? '',
      branch: s.branch || 'main',
      username: s.username ?? '',
      token: '',
      autoCommitMinutes: s.autoCommitMinutes,
      autoSync: s.autoSync,
      lfs: s.lfs ?? false,
      authorName: s.authorName,
      authorEmail: s.authorEmail
    };
  }

  let form = $state(untrack(() => formFrom(status)));
  let saving = $state(false);
  let saved = $state(false);
  let settingsError = $state<string | null>(null);
  let working = $state<string | null>(null);
  let actionError = $state<string | null>(null);
  let actionResult = $state<string | null>(null);
  let commitMessage = $state('');

  const message = (cause: unknown) =>
    cause instanceof ApiError ? cause.message : 'Could not reach the server.';

  async function save(event: SubmitEvent) {
    event.preventDefault();
    saving = true;
    saved = false;
    settingsError = null;
    try {
      let body: GitSettings = { ...form, autoCommitMinutes: Number(form.autoCommitMinutes) || 0 };
      if (!body.token) delete body.token;
      await saveGitSettings(projectId, body);
      form.token = '';
      saved = true;
      await invalidateAll();
    } catch (cause) {
      settingsError = message(cause);
    } finally {
      saving = false;
    }
  }

  async function removeToken() {
    saving = true;
    settingsError = null;
    try {
      await saveGitSettings(projectId, { ...formFrom(status), token: '' });
      await invalidateAll();
    } catch (cause) {
      settingsError = message(cause);
    } finally {
      saving = false;
    }
  }

  async function turnOff() {
    saving = true;
    settingsError = null;
    try {
      await disconnectGit(projectId);
      await invalidateAll();
      form = formFrom({ ...status, remoteUrl: null, autoCommitMinutes: 0 });
    } catch (cause) {
      settingsError = message(cause);
    } finally {
      saving = false;
    }
  }

  async function run(label: string, action: () => Promise<string>) {
    working = label;
    actionError = null;
    actionResult = null;
    try {
      actionResult = await action();
    } catch (cause) {
      actionError = message(cause);
    } finally {
      working = null;
      await invalidateAll();
    }
  }

  const syncNow = (prefer?: 'ours' | 'theirs') =>
    run('sync', async () => {
      let result = await gitSync(projectId, prefer);
      let parts = [
        result.committed ? 'committed changes' : 'nothing new to commit',
        result.pulled ? 'pulled remote changes' : 'no remote changes',
        result.pushed ? 'pushed' : 'nothing to push'
      ];
      return `Synced: ${parts.join(', ')}.`;
    });

  const commitNow = () =>
    run('commit', async () => {
      let sent = commitMessage;
      let result = await gitCommit(projectId, sent);
      if (commitMessage === sent) commitMessage = '';
      return result.committed ? 'Committed.' : 'No changes to commit.';
    });

  $effect(() => {
    if (!status.running || working !== null) return;
    let timer = setInterval(() => invalidateAll(), 3000);
    return () => clearInterval(timer);
  });

  const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : 'never');
</script>

<div class="mb-8 rounded-lg border border-border bg-card p-4">
  <h2 class="mb-4 flex items-center gap-2 text-lg font-semibold">
    <GitBranch class="h-4 w-4" />
    Git sync
  </h2>
  <p class="mb-3 text-sm text-muted-foreground">
    Keep the project's files in a git repository. Each sync commits your changes, pulls changes from
    the remote and pushes yours. Leave the remote empty to keep local history only.
  </p>

  <form class="grid gap-3 sm:grid-cols-2" onsubmit={save}>
    <div class="sm:col-span-2">
      <Label class="mb-1.5" for="git-remote">Remote repository URL</Label>
      <Input
        id="git-remote"
        bind:value={form.remoteUrl}
        placeholder="https://github.com/you/world.git"
        autocomplete="off"
        spellcheck="false"
      />
    </div>
    <div>
      <Label class="mb-1.5" for="git-branch">Branch</Label>
      <Input id="git-branch" bind:value={form.branch} autocomplete="off" />
    </div>
    <div>
      <Label class="mb-1.5" for="git-interval"
        >Commit automatically every (minutes, 0 for never)</Label
      >
      <Input id="git-interval" type="number" min="0" bind:value={form.autoCommitMinutes} />
    </div>
    <div>
      <Label class="mb-1.5" for="git-username">Username</Label>
      <Input id="git-username" bind:value={form.username} autocomplete="off" />
    </div>
    <div>
      <Label class="mb-1.5" for="git-token">Access token or password</Label>
      <Input
        id="git-token"
        type="password"
        bind:value={form.token}
        placeholder={status.hasToken ? 'Saved; leave empty to keep it' : 'For HTTPS remotes'}
        autocomplete="new-password"
      />
    </div>
    <div>
      <Label class="mb-1.5" for="git-author">Commit author</Label>
      <Input id="git-author" bind:value={form.authorName} autocomplete="off" />
    </div>
    <div>
      <Label class="mb-1.5" for="git-email">Commit email</Label>
      <Input id="git-email" bind:value={form.authorEmail} autocomplete="off" />
    </div>
    <label class="flex items-center gap-2 text-sm sm:col-span-2">
      <input type="checkbox" bind:checked={form.autoSync} />
      Pull and push on each automatic commit
    </label>
    <label class="flex items-center gap-2 text-sm sm:col-span-2">
      <input type="checkbox" bind:checked={form.lfs} disabled={!status.lfsAvailable && !form.lfs} />
      Store images in Git LFS
      <span class="text-muted-foreground">
        {status.lfsAvailable
          ? '(keeps the repository small; the remote must support LFS)'
          : '(Git LFS is not installed on this server)'}
      </span>
    </label>
    <div class="flex flex-wrap items-center gap-3 sm:col-span-2">
      <Button type="submit" disabled={saving}>
        {status.configured ? 'Save git settings' : 'Turn on git sync'}
      </Button>
      {#if status.hasToken}
        <Button type="button" variant="outline" disabled={saving} onclick={removeToken}
          >Remove saved token</Button
        >
      {/if}
      {#if status.configured}
        <Button type="button" variant="outline" disabled={saving} onclick={turnOff}
          >Turn off git sync</Button
        >
      {/if}
      {#if saved && !settingsError}<span class="text-sm text-muted-foreground">Saved.</span>{/if}
    </div>
    {#if settingsError}
      <p role="alert" class="text-sm text-destructive sm:col-span-2">{settingsError}</p>
    {/if}
  </form>

  {#if status.configured}
    <div class="mt-4 border-t border-border pt-4">
      <p class="mb-3 text-sm text-muted-foreground">
        Last sync: {when(status.lastSyncAt)}. Last commit: {when(status.lastCommitAt)}.
        {status.pendingChanges === 1
          ? '1 file changed since the last commit.'
          : `${status.pendingChanges} files changed since the last commit.`}
      </p>
      <div class="flex flex-wrap items-center gap-3">
        <Button
          onclick={() => syncNow()}
          disabled={working !== null || status.running || !status.remoteUrl}
        >
          {working === 'sync' ? 'Syncing…' : 'Sync now'}
        </Button>
        <Input
          class="max-w-xs"
          aria-label="Commit message"
          placeholder="Commit message (optional)"
          bind:value={commitMessage}
        />
        <Button variant="outline" onclick={commitNow} disabled={working !== null || status.running}>
          {working === 'commit' ? 'Committing…' : 'Commit now'}
        </Button>
      </div>
      {#if actionResult}<p class="mt-2 text-sm text-muted-foreground">{actionResult}</p>{/if}
      {#if actionError || status.lastError}
        <p role="alert" class="mt-2 text-sm text-destructive">
          {actionError ?? status.lastError}
        </p>
      {/if}
      {#if status.recoveredRefs?.length}
        <div role="status" class="mt-2 rounded-md border border-border p-2 text-sm">
          Edits made while an interrupted merge was being repaired were saved in git, not in the
          project. View them on the server with <code>git show &lt;ref&gt;</code>:
          <ul class="mt-1 font-mono text-xs">
            {#each status.recoveredRefs as ref (ref)}<li>{ref}</li>{/each}
          </ul>
        </div>
      {/if}
      {#if status.lastStatus === 'conflict'}
        <div class="mt-2 flex flex-wrap gap-3">
          <Button variant="outline" disabled={working !== null} onclick={() => syncNow('ours')}>
            Sync, keeping this project's version of conflicts
          </Button>
          <Button variant="outline" disabled={working !== null} onclick={() => syncNow('theirs')}>
            Sync, taking the remote's version of conflicts
          </Button>
        </div>
      {/if}
      {#if status.history.length}
        <h3 class="mt-4 mb-2 text-sm font-medium">Recent commits</h3>
        <ul class="space-y-1 text-sm">
          {#each status.history as entry (entry.hash)}
            <li>
              <span class="font-mono text-xs text-muted-foreground">{entry.hash.slice(0, 7)}</span>
              {entry.message}
              <span class="text-muted-foreground">
                ({entry.author}, {new Date(entry.date).toLocaleString()})</span
              >
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  {/if}
</div>
