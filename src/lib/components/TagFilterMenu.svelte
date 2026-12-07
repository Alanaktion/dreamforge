<script lang="ts">
  import { DropdownMenu } from 'bits-ui';
  import { Button } from '$lib/components/ui/button';
  import { Check, ChevronDown, Tag } from '@lucide/svelte';

  let {
    tags,
    selected,
    onToggle
  }: {
    tags: { tag: string; count: number }[];
    selected: string[];
    onToggle: (tag: string) => void;
  } = $props();
</script>

<DropdownMenu.Root>
  <DropdownMenu.Trigger>
    {#snippet child({ props })}
      <Button
        {...props}
        variant={selected.length > 0 ? 'secondary' : 'outline'}
        size="sm"
        aria-label={selected.length > 0
          ? `Filter by tag, ${selected.length} selected`
          : 'Filter by tag'}
      >
        <Tag class="h-3.5 w-3.5" />
        Tags{#if selected.length > 0}<span class="text-xs">({selected.length})</span>{/if}
        <ChevronDown class="h-3.5 w-3.5 opacity-60" />
      </Button>
    {/snippet}
  </DropdownMenu.Trigger>
  <DropdownMenu.Portal>
    <DropdownMenu.Content
      class="bg-popover text-popover-foreground ring-foreground/5 dark:ring-foreground/10 z-50 max-h-80 min-w-48 overflow-y-auto rounded-xl p-1 text-sm shadow-lg ring-1 outline-hidden"
      align="start"
      sideOffset={4}
    >
      {#each tags as { tag, count } (tag)}
        <DropdownMenu.CheckboxItem
          class="relative flex cursor-default select-none items-center gap-2 rounded-lg px-2 py-1.5 outline-hidden data-highlighted:bg-secondary"
          closeOnSelect={false}
          checked={selected.includes(tag)}
          onCheckedChange={() => onToggle(tag)}
        >
          {#snippet children({ checked })}
            <span class="flex h-4 w-4 items-center justify-center">
              {#if checked}<Check class="h-4 w-4" />{/if}
            </span>
            <span class="flex-1">{tag}</span>
            <span class="text-xs text-muted-foreground">{count}</span>
          {/snippet}
        </DropdownMenu.CheckboxItem>
      {/each}
    </DropdownMenu.Content>
  </DropdownMenu.Portal>
</DropdownMenu.Root>
