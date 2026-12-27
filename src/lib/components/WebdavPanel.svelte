<script lang="ts">
  import { page } from '$app/state';
  import { invalidateAll } from '$app/navigation';
  import { ApiError } from '$lib/api';
  import { setWebdavEnabled, type WebdavStatus } from '$lib/api/webdav';
  import { FolderOpen } from '@lucide/svelte';

  let { projectId, status }: { projectId: string; status: WebdavStatus } = $props();

  let error = $state<string | null>(null);
  let saving = $state(false);
  let address = $derived(`${page.url.origin}/dav/${encodeURIComponent(status.folder)}/`);

  async function toggle(input: HTMLInputElement) {
    const enabled = input.checked;
    error = null;
    saving = true;
    try {
      await setWebdavEnabled(projectId, enabled);
    } catch (cause) {
      input.checked = !enabled;
      error = cause instanceof ApiError ? cause.message : 'Could not reach the server.';
    }
    try {
      await invalidateAll();
    } finally {
      saving = false;
    }
  }
</script>

<div class="mb-8 rounded-lg border border-border bg-card p-4">
  <h2 class="mb-4 flex items-center gap-2 text-lg font-semibold">
    <FolderOpen class="h-4 w-4" />
    WebDAV
  </h2>
  <p class="mb-3 text-sm text-muted-foreground">
    Open this project's files in a file manager or another editor. Editors can change files and
    commenters can read them. Deleted entities, scenes and images go to the trash.
  </p>
  <label class="flex items-center gap-2 text-sm">
    <input
      type="checkbox"
      checked={status.enabled}
      disabled={saving}
      onchange={(e) => toggle(e.currentTarget as HTMLInputElement)}
    />
    Allow access over WebDAV
  </label>
  {#if error}<p role="alert" class="mt-2 text-sm text-destructive">{error}</p>{/if}
  {#if status.enabled}
    <input
      readonly
      value={address}
      aria-label="WebDAV address"
      class="mt-3 w-full rounded border border-border bg-transparent p-2 font-mono text-xs"
      onfocus={(e) => e.currentTarget.select()}
    />
    <p class="mt-2 text-sm text-muted-foreground">
      Sign in with your username and an app password from your
      <a class="underline" href="/account">Account page</a>.
    </p>
  {/if}
</div>
