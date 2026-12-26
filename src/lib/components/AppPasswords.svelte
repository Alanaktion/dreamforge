<script lang="ts">
  import { page } from '$app/state';
  import { invalidateAll } from '$app/navigation';
  import { ApiError } from '$lib/api';
  import { createAppPassword, revokeAppPassword, type AppPassword } from '$lib/api/webdav';
  import { Button } from '$lib/components/ui/button';

  let { passwords, username }: { passwords: AppPassword[]; username: string } = $props();

  let name = $state('');
  let currentPassword = $state('');
  let created = $state<{ name: string; password: string } | null>(null);
  let createError = $state<string | null>(null);
  let revokeError = $state<string | null>(null);
  let working = $state(false);

  const message = (cause: unknown) =>
    cause instanceof ApiError ? cause.message : 'Could not reach the server.';
  const day = (iso: string) => new Date(iso).toLocaleDateString();

  async function create(event: SubmitEvent) {
    event.preventDefault();
    working = true;
    createError = null;
    try {
      created = await createAppPassword(name, currentPassword);
      name = '';
      currentPassword = '';
      await invalidateAll();
    } catch (cause) {
      createError = message(cause);
    } finally {
      working = false;
    }
  }

  async function revoke(id: string) {
    revokeError = null;
    try {
      await revokeAppPassword(id);
      await invalidateAll();
    } catch (cause) {
      revokeError = message(cause);
    }
  }
</script>

<section class="mt-8 space-y-3 rounded-lg border border-border p-4">
  <h2 class="text-lg font-semibold">App passwords</h2>
  <p class="text-sm text-muted-foreground">
    Open project files from a file manager or editor over WebDAV. Connect to
    <code class="break-all">{page.url.origin}/dav/</code> and sign in as
    <strong>{username}</strong> with an app password. Your normal password doesn't work there. Projects
    appear once their owner turns on WebDAV in project settings.
  </p>
  {#if passwords.length}
    <ul class="space-y-2">
      {#each passwords as password (password.id)}
        <li class="flex items-center gap-2 rounded-md border border-border p-2 text-sm">
          <span class="min-w-0 flex-1">
            <span class="block truncate font-medium">{password.name}</span>
            <span class="text-xs text-muted-foreground">
              Created {day(password.createdAt)},
              {password.lastUsedAt ? `last used ${day(password.lastUsedAt)}` : 'never used'}
            </span>
          </span>
          <Button
            variant="ghost"
            size="xs"
            class="text-destructive"
            aria-label="Revoke {password.name}"
            onclick={() => revoke(password.id)}>Revoke</Button
          >
        </li>
      {/each}
    </ul>
  {/if}
  {#if revokeError}<p role="alert" class="text-sm text-destructive">{revokeError}</p>{/if}
  {#if created}
    <div role="status" class="space-y-2 rounded-md border border-border bg-secondary p-3 text-sm">
      <p>Copy the password for {created.name} now. It won't be shown again.</p>
      <div class="flex items-center gap-2">
        <input
          readonly
          value={created.password}
          aria-label="New app password"
          class="min-w-0 flex-1 rounded border bg-background p-2 font-mono text-xs"
          onfocus={(e) => e.currentTarget.select()}
        />
        <Button
          type="button"
          variant="outline"
          size="sm"
          onclick={() => navigator.clipboard?.writeText(created?.password ?? '')}>Copy</Button
        >
      </div>
    </div>
  {/if}
  <form class="grid gap-3" onsubmit={create}>
    <label
      >App password name <input
        class="w-full rounded border p-2"
        bind:value={name}
        placeholder="e.g. MacBook"
        maxlength="100"
        autocomplete="off"
        required
      /></label
    >
    <label
      >Confirm with your account password <input
        class="w-full rounded border p-2"
        type="password"
        bind:value={currentPassword}
        autocomplete="current-password"
        required
      /></label
    >
    {#if createError}<p role="alert" class="text-sm text-destructive">{createError}</p>{/if}
    <Button type="submit" variant="outline" disabled={working}>Create app password</Button>
  </form>
</section>
