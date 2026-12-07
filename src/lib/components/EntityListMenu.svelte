<script lang="ts">
  import { DropdownMenu } from 'bits-ui';
  import { Button } from '$lib/components/ui/button';
  import { Check, Columns3, Download, Ellipsis, Upload } from '@lucide/svelte';
  import { LOCKED_COLUMNS, type GridColumn } from '$lib/utils/entityGrid';
  import type { EntitySort } from '$lib/utils/entityFilter';

  let {
    sort,
    onSort,
    onExport,
    importHref = null,
    columns = null
  }: {
    sort: EntitySort;
    onSort: (sort: EntitySort) => void;
    onExport: () => void;
    /** Link to the CSV import page, or null when the user can't edit. */
    importHref?: string | null;
    /** Column picker, shown in table layout only. */
    columns?: {
      all: GridColumn[];
      visible: Set<string>;
      customized: boolean;
      onChange: (keys: string[]) => void;
      onReset: () => void;
    } | null;
  } = $props();

  const SORTS: { value: EntitySort; label: string }[] = [
    { value: 'modified', label: 'Recently edited' },
    { value: 'created', label: 'Recently created' },
    { value: 'name', label: 'Name A–Z' }
  ];

  const itemClass =
    'relative flex cursor-default select-none items-center gap-2 rounded-lg px-2 py-1.5 text-sm outline-hidden data-highlighted:bg-secondary data-disabled:opacity-50';
  const contentClass =
    'bg-popover text-popover-foreground ring-foreground/5 dark:ring-foreground/10 z-50 min-w-48 rounded-xl p-1 text-sm shadow-lg ring-1 outline-hidden';
  const headingClass = 'px-2 pt-1.5 pb-1 text-xs font-medium text-muted-foreground';

  let choices = $derived(columns ? columns.all.filter((c) => !LOCKED_COLUMNS.includes(c.key)) : []);
  let hiddenCount = $derived(
    columns ? choices.filter((c) => !columns.visible.has(c.key)).length : 0
  );

  function toggleColumn(key: string, on: boolean) {
    if (!columns) return;
    let all = columns.all.map((c) => c.key);
    columns.onChange(all.filter((k) => (k === key ? on : columns.visible.has(k))));
  }
</script>

<DropdownMenu.Root>
  <DropdownMenu.Trigger>
    {#snippet child({ props })}
      <Button {...props} variant="ghost" size="icon-sm" aria-label="More options">
        <Ellipsis class="h-4 w-4" />
      </Button>
    {/snippet}
  </DropdownMenu.Trigger>
  <DropdownMenu.Portal>
    <DropdownMenu.Content class={contentClass} align="end" sideOffset={4}>
      {#if columns}
        <DropdownMenu.Sub>
          <DropdownMenu.SubTrigger class={itemClass}>
            <Columns3 class="h-4 w-4" />
            Columns
            {#if hiddenCount > 0}
              <span class="ml-auto pl-2 text-xs text-muted-foreground">{hiddenCount} hidden</span>
            {/if}
          </DropdownMenu.SubTrigger>
          <DropdownMenu.SubContent class="{contentClass} max-h-96 w-64 overflow-y-auto">
            <p class={headingClass}>
              Show the fields you are filling in. Name and status always stay.
            </p>
            {#each choices as column (column.key)}
              <DropdownMenu.CheckboxItem
                class={itemClass}
                closeOnSelect={false}
                checked={columns.visible.has(column.key)}
                onCheckedChange={(on) => toggleColumn(column.key, on)}
              >
                {#snippet children({ checked })}
                  <span class="flex h-4 w-4 items-center justify-center">
                    {#if checked}<Check class="h-4 w-4" />{/if}
                  </span>
                  {column.label}
                {/snippet}
              </DropdownMenu.CheckboxItem>
            {/each}
            {#if columns.customized}
              <DropdownMenu.Separator class="my-1 h-px bg-border" />
              <DropdownMenu.Item class={itemClass} onSelect={columns.onReset}>
                Reset to filled-in columns
              </DropdownMenu.Item>
            {/if}
          </DropdownMenu.SubContent>
        </DropdownMenu.Sub>
        <DropdownMenu.Separator class="my-1 h-px bg-border" />
      {/if}
      <DropdownMenu.Group>
        <DropdownMenu.GroupHeading class={headingClass}>Sort by</DropdownMenu.GroupHeading>
        <DropdownMenu.RadioGroup value={sort} onValueChange={(v) => onSort(v as EntitySort)}>
          {#each SORTS as option (option.value)}
            <DropdownMenu.RadioItem class={itemClass} value={option.value}>
              {#snippet children({ checked })}
                <span class="flex h-4 w-4 items-center justify-center">
                  {#if checked}<Check class="h-4 w-4" />{/if}
                </span>
                {option.label}
              {/snippet}
            </DropdownMenu.RadioItem>
          {/each}
        </DropdownMenu.RadioGroup>
      </DropdownMenu.Group>
      <DropdownMenu.Separator class="my-1 h-px bg-border" />
      <DropdownMenu.Item class={itemClass} onSelect={onExport}>
        <Download class="h-4 w-4" />
        Export CSV
      </DropdownMenu.Item>
      {#if importHref}
        <DropdownMenu.Item class={itemClass}>
          {#snippet child({ props })}
            <a {...props} href={importHref}>
              <Upload class="h-4 w-4" />
              Import CSV
            </a>
          {/snippet}
        </DropdownMenu.Item>
      {/if}
    </DropdownMenu.Content>
  </DropdownMenu.Portal>
</DropdownMenu.Root>
