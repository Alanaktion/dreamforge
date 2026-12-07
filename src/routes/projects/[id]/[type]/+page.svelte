<script lang="ts">
  import { csvUrl } from '$lib/api/transfer';
  import { page } from '$app/state';
  import { untrack } from 'svelte';
  import { goto, invalidateAll } from '$app/navigation';
  import { ApiError } from '$lib/api';
  import { createEntity, createFormValues, restoreFromTrash } from '$lib/api/entities';
  import { ENTITY_FIELDS, ENTITY_LABELS, ENTITY_PLURAL } from '$lib/entityFields';
  import { parseQuickAdd } from '$lib/utils/quickAdd';
  import { entityTypeToRoute } from '$lib/utils/entityTypes';
  import Editor from '$lib/components/Editor.svelte';
  import EntityCardList from '$lib/components/EntityCardList.svelte';
  import EntityGrid from '$lib/components/EntityGrid.svelte';
  import EntityListMenu from '$lib/components/EntityListMenu.svelte';
  import TagFilterMenu from '$lib/components/TagFilterMenu.svelte';
  import * as Popover from '$lib/components/ui/popover/index.js';
  import {
    buildGridColumns,
    applyCellValue,
    defaultVisibleKeys,
    sortRows,
    LOCKED_COLUMNS,
    STATUS_OPTIONS,
    type GridColumn,
    type SortDirection
  } from '$lib/utils/entityGrid';
  import { filterEntities, collectTags, type EntitySort } from '$lib/utils/entityFilter';
  import { cn } from '$lib/utils';
  import type { EntityType } from '$lib/types';
  import { Plus, Search, Undo2, LayoutList, Table2, CircleHelp } from '@lucide/svelte';
  import { Button } from '$lib/components/ui/button';
  import { Input } from '$lib/components/ui/input';
  import { Label } from '$lib/components/ui/label';
  import { Textarea } from '$lib/components/ui/textarea';
  import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue
  } from '$lib/components/ui/select';

  let showCreate = $state(false);
  let newName = $state('');
  let newBody = $state('');
  let selectedTemplate = $state('');
  let searchQuery = $state('');
  let statusFilter = $state('');
  let tagFilters = $state<string[]>([]);
  let sort = $state<EntitySort>('modified');
  let toastMessage = $state('');
  let toastTrashId = $state('');
  let toastTimer: ReturnType<typeof setTimeout> | null = null;
  let toastVisible = $state(false);
  let layout = $state<'cards' | 'table'>('cards');
  let quickName = $state('');
  let quickInput = $state<HTMLInputElement | null>(null);
  let quickAdded = $state<string[]>([]);
  let quickError = $state('');

  let role = $derived(page.data?.role || 'owner');
  let canEdit = $derived(role !== 'commenter');

  const LAYOUT_KEY = $derived(`entity-layout-${page.data?.entityType || 'entity'}`);

  // The command palette links here with ?new=1 to jump straight into creation.
  $effect(() => {
    if (page.url.searchParams.get('new')) showCreate = true;
  });

  $effect(() => {
    const stored = localStorage.getItem(LAYOUT_KEY);
    if (stored === 'table' || stored === 'cards') layout = stored;
  });

  function setLayout(l: 'cards' | 'table') {
    layout = l;
    localStorage.setItem(LAYOUT_KEY, l);
  }

  function showToast(message: string, trashId: string) {
    toastMessage = message;
    toastTrashId = trashId;
    toastVisible = true;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastVisible = false;
    }, 5000);
  }

  function cancelDelete() {
    if (toastTimer) clearTimeout(toastTimer);
    toastVisible = false;
  }

  function selectTemplate(templateId: string) {
    selectedTemplate = templateId;
    const templates = page.data?.templates || [];
    const tpl = templates.find((t: any) => t.id === templateId);
    newBody = tpl?.body || '';
  }

  function downloadCsv() {
    const route = entityTypeToRoute(page.data?.entityType || 'character');
    window.location.assign(csvUrl(page.params.id ?? '', route));
  }

  let allEntities = $state<any[]>(page.data?.entities || []);

  $effect(() => {
    allEntities = page.data?.entities || [];
  });

  let availableTags = $derived(collectTags(allEntities));

  let entities = $derived(
    filterEntities(allEntities, {
      query: searchQuery,
      status: statusFilter,
      tags: tagFilters,
      sort
    })
  );

  function toggleTag(tag: string) {
    tagFilters = tagFilters.includes(tag)
      ? tagFilters.filter((t) => t !== tag)
      : [...tagFilters, tag];
  }

  function clearFilters() {
    searchQuery = '';
    statusFilter = '';
    tagFilters = [];
  }

  let filtersActive = $derived(!!searchQuery || !!statusFilter || tagFilters.length > 0);

  let gridColumns = $derived(buildGridColumns(page.data?.customFields || []));

  const COLUMNS_KEY = $derived(`entity-columns-${page.data?.entityType || 'entity'}`);
  let columnChoice = $state<string[] | null>(null);
  let autoKeys = $state<Set<string>>(
    untrack(() => defaultVisibleKeys(page.data?.entities || [], gridColumns))
  );

  $effect(() => {
    const stored = localStorage.getItem(COLUMNS_KEY);
    try {
      const parsed = stored ? JSON.parse(stored) : null;
      columnChoice = Array.isArray(parsed) ? parsed : null;
    } catch {
      columnChoice = null;
    }
  });

  // Auto columns are fixed when a list loads, so clearing a field never makes its column vanish.
  $effect(() => {
    const signature = `${page.data?.entityType}:${gridColumns.map((c) => c.key).join(',')}`;
    untrack(() => {
      if (signature) autoKeys = defaultVisibleKeys(page.data?.entities || [], gridColumns);
    });
  });

  let visibleKeys = $derived(
    columnChoice ? new Set([...columnChoice, ...LOCKED_COLUMNS]) : autoKeys
  );
  let shownColumns = $derived(gridColumns.filter((c) => visibleKeys.has(c.key)));

  function chooseColumns(keys: string[]) {
    columnChoice = keys;
    localStorage.setItem(COLUMNS_KEY, JSON.stringify(keys));
    if (gridSort && !keys.includes(gridSort.key) && !LOCKED_COLUMNS.includes(gridSort.key)) {
      gridSort = null;
    }
  }

  function resetColumns() {
    columnChoice = null;
    localStorage.removeItem(COLUMNS_KEY);
    autoKeys = defaultVisibleKeys(allEntities, gridColumns);
  }

  let gridSort = $state<{ key: string; dir: SortDirection } | null>(null);
  let gridOrder = $state<string[]>([]);

  function toggleGridSort(key: string) {
    if (gridSort?.key !== key) gridSort = { key, dir: 'asc' };
    else if (gridSort.dir === 'asc') gridSort = { key, dir: 'desc' };
    else gridSort = null;
  }

  // Row order is fixed when the view is (re)sorted or filtered, not on every edit or add:
  // rows keep their place while you type, and a row you add lands at the bottom.
  $effect(() => {
    void [
      layout,
      entityType,
      searchQuery,
      statusFilter,
      tagFilters.join(','),
      sort,
      gridSort?.key,
      gridSort?.dir
    ];
    untrack(() => {
      const column = gridSort ? gridColumns.find((c) => c.key === gridSort!.key) : undefined;
      const ordered = column && gridSort ? sortRows(entities, column, gridSort.dir) : entities;
      gridOrder = ordered.map((e) => e.id);
    });
  });

  let gridRows = $derived.by(() => {
    const byId = new Map(entities.map((e) => [e.id, e]));
    const placed = new Set(gridOrder);
    return [
      ...gridOrder.filter((id) => byId.has(id)).map((id) => byId.get(id)!),
      ...entities.filter((e) => !placed.has(e.id))
    ];
  });

  function failure(cause: unknown, fallback: string): string {
    return cause instanceof ApiError ? cause.message : fallback;
  }

  /** "Vess: cynical, smuggler" adds Vess with two traits, where the type has traits. */
  async function quickCreate(input: string) {
    const allowTraits = ENTITY_FIELDS[entityType].some(
      (f) => f.key === 'traits' && f.type === 'tags'
    );
    const { name, traits } = parseQuickAdd(input, allowTraits);
    if (!name) throw new ApiError(400, 'Name is required');
    return createEntity(page.params.id!, entityType, name, traits.length > 0 ? { traits } : {});
  }

  async function addGridRow(name: string): Promise<string | null> {
    try {
      await quickCreate(name);
      await invalidateAll();
      return null;
    } catch (cause) {
      return failure(cause, 'Could not add row');
    }
  }

  let createError = $state('');

  async function submitCreate(event: SubmitEvent) {
    event.preventDefault();
    const form = event.currentTarget as HTMLFormElement;
    createError = '';
    try {
      const fields = createFormValues(form, page.data?.customFields || []);
      const body = entityType === 'note' ? newBody : '';
      const created = await createEntity(page.params.id!, entityType, newName, fields, body);
      showCreate = false;
      newName = '';
      goto(`/projects/${page.params.id}/${route}/${created.id}`);
    } catch (cause) {
      createError = failure(cause, 'Could not create');
    }
  }

  async function submitQuick(event: SubmitEvent) {
    event.preventDefault();
    quickError = '';
    try {
      const created = await quickCreate(quickName);
      quickAdded = [created.name, ...quickAdded].slice(0, 5);
      quickName = '';
      await invalidateAll();
    } catch (cause) {
      quickError = failure(cause, 'Could not add');
    }
    quickInput?.focus();
  }

  async function undoDelete() {
    try {
      await restoreFromTrash(page.params.id!, toastTrashId);
      cancelDelete();
      await invalidateAll();
    } catch (cause) {
      toastMessage = failure(cause, 'Could not restore');
    }
  }

  let entityType = $derived((page.data?.entityType || 'character') as EntityType);
  let route = $derived(entityTypeToRoute(entityType));
  const EMPTY_TIPS: Record<EntityType, string> = {
    character: 'Characters hold who your people are, what they want, and what they hide.',
    organization: 'Organizations track the guilds, families, and factions that shape your world.',
    location: 'Locations keep places consistent, from whole continents to a single room.',
    culture: 'Cultures capture languages, rituals, and values shared by a people.',
    species: 'Species describe the creatures and peoples who live in your world.',
    item: 'Items track artifacts, weapons, and heirlooms that matter to the plot.',
    note: 'Notes are for everything else: research, ideas, and rules of your world.'
  };
  let emptyMessage = $derived(
    `No ${ENTITY_PLURAL[entityType].toLowerCase()} yet. ${EMPTY_TIPS[entityType]} Add one above, and mention it in a scene with @.`
  );

  function entityHref(entity: Record<string, any>) {
    return `/projects/${page.params.id}/${entityTypeToRoute(entity.type)}/${entity.id}`;
  }

  /** Mirror a saved cell edit onto the local row so the grid updates without a reload. */
  function applySavedCell(entityId: string, column: GridColumn, raw: string, revision?: string) {
    allEntities = allEntities.map((e) =>
      e.id === entityId ? { ...applyCellValue(e, column, raw), revision } : e
    );
  }
</script>

<svelte:head>
  <title
    >{page.data?.entityType ? ENTITY_PLURAL[page.data.entityType as EntityType] : 'Entities'} — {page
      .data?.projectName || 'Project'} — DreamForge</title
  >
</svelte:head>

<div
  class={cn(
    'mx-auto',
    layout === 'table' ? 'flex h-full min-h-80 flex-col p-3 sm:p-4' : 'max-w-5xl p-4 sm:p-6'
  )}
>
  <div class="mb-3 flex shrink-0 flex-wrap items-center gap-2">
    <h1 class="order-1 mr-1 text-lg font-semibold">
      {page.data?.entityType ? ENTITY_PLURAL[page.data.entityType as EntityType] : 'Entities'}
    </h1>
    <div class="order-3 flex w-full flex-wrap items-center gap-2 sm:order-2 sm:w-auto">
      <div class="relative min-w-40 flex-1 sm:w-56 sm:flex-none">
        <Search
          class="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
        />
        <input
          type="search"
          placeholder="Search by name..."
          aria-label="Search by name"
          bind:value={searchQuery}
          class="h-8 w-full rounded-lg border border-input bg-background pl-8 pr-2 text-sm"
        />
      </div>
      <select
        bind:value={statusFilter}
        aria-label="Filter by status"
        class="h-8 rounded-lg border border-input bg-background px-2 text-xs"
      >
        <option value="">Any status</option>
        {#each STATUS_OPTIONS as option (option.value)}
          <option value={option.value}>{option.label}</option>
        {/each}
      </select>
      {#if availableTags.length > 0}
        <TagFilterMenu tags={availableTags} selected={tagFilters} onToggle={toggleTag} />
      {/if}
      <span class="text-xs text-muted-foreground" aria-live="polite">
        {entities.length} of {allEntities.length}
      </span>
      {#if filtersActive}
        <Button size="xs" variant="ghost" onclick={clearFilters}>Clear</Button>
      {/if}
    </div>

    <div class="order-2 ml-auto flex items-center gap-1 sm:order-3">
      {#if layout === 'table'}
        <Popover.Root>
          <Popover.Trigger>
            {#snippet child({ props })}
              <Button {...props} variant="ghost" size="icon-sm" aria-label="Table tips">
                <CircleHelp class="h-4 w-4" />
              </Button>
            {/snippet}
          </Popover.Trigger>
          <Popover.Content class="w-80 gap-2 text-xs" align="end">
            <p class="font-medium text-sm">Working in the table</p>
            <ul class="list-disc space-y-1 pl-4 text-muted-foreground">
              <li>Click a cell, then use the arrow keys to move.</li>
              <li>Type or press Enter to edit. Enter or Tab commits, Escape cancels.</li>
              <li>Space toggles checkboxes, Delete clears a cell.</li>
              <li>Ctrl/⌘+D fills down. Paste cells copied from a spreadsheet.</li>
              <li>Click a column header to sort.</li>
            </ul>
          </Popover.Content>
        </Popover.Root>
      {/if}
      <div
        class="flex overflow-hidden rounded-lg border border-border"
        role="group"
        aria-label="Layout"
      >
        <Button
          variant="ghost"
          size="icon-sm"
          onclick={() => setLayout('cards')}
          class={cn('rounded-none', layout === 'cards' && 'bg-secondary')}
          aria-label="Card layout"
          title="Cards"
          aria-pressed={layout === 'cards'}
        >
          <LayoutList class="h-4 w-4" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          onclick={() => setLayout('table')}
          class={cn('rounded-none', layout === 'table' && 'bg-secondary')}
          aria-label="Table layout"
          title="Table"
          aria-pressed={layout === 'table'}
        >
          <Table2 class="h-4 w-4" />
        </Button>
      </div>
      <EntityListMenu
        {sort}
        onSort={(s) => (sort = s)}
        onExport={downloadCsv}
        importHref={canEdit ? `/projects/${page.params.id}/${route}/import-csv` : null}
        columns={layout === 'table'
          ? {
              all: gridColumns,
              visible: visibleKeys,
              customized: columnChoice !== null,
              onChange: chooseColumns,
              onReset: resetColumns
            }
          : null}
      />
      {#if canEdit}
        <Button size="sm" onclick={() => (showCreate = !showCreate)}>
          <Plus class="h-4 w-4" />
          <span class="sr-only sm:not-sr-only"
            >New {page.data?.entityType
              ? ENTITY_LABELS[page.data.entityType as EntityType]
              : ''}</span
          >
        </Button>
      {/if}
    </div>
  </div>
  {#if showCreate && canEdit}
    <div class="mb-4 shrink-0 rounded-lg border border-border bg-card p-4">
      <form onsubmit={submitCreate} class="space-y-4">
        <div class="space-y-1.5">
          <Label for="name">Name</Label>
          <Input
            id="name"
            name="name"
            type="text"
            required
            bind:value={newName}
            placeholder="Enter name..."
          />
        </div>
        {#if page.data?.entityType === 'note' && (page.data?.templates || []).length > 0}
          <div class="space-y-1.5">
            <Label for="template">Template (optional)</Label>
            <Select type="single" value={selectedTemplate} onValueChange={(v) => selectTemplate(v)}>
              <SelectTrigger id="template" class="w-full">
                <SelectValue placeholder="Blank note" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="">Blank note</SelectItem>
                {#each page.data?.templates || [] as tmpl}
                  <SelectItem value={tmpl.id}>{tmpl.name} — {tmpl.description}</SelectItem>
                {/each}
              </SelectContent>
            </Select>
          </div>
          {#if newBody}
            <div class="space-y-1.5">
              <Label for="body">Content (edit as needed)</Label>
              <Editor
                content={newBody}
                entities={page.data?.entities || []}
                onUpdate={(md) => (newBody = md)}
              />
            </div>
          {/if}
        {/if}
        {#if (page.data?.customFields || []).length > 0}
          <div class="border-t border-border pt-3">
            <p class="mb-2 text-xs font-medium text-muted-foreground">Custom Fields</p>
            {#each page.data.customFields as field}
              <div class="mb-2">
                <Label for="cf-{field.key}" class="text-xs text-muted-foreground mb-0.5">
                  {field.label}
                  {#if field.required}<span class="text-destructive">*</span>{/if}
                </Label>
                {#if field.type === 'boolean'}
                  <input
                    id="cf-{field.key}"
                    name={field.key}
                    type="checkbox"
                    class="rounded border-input"
                  />
                {:else if field.type === 'date'}
                  <Input id="cf-{field.key}" name={field.key} type="date" class="mt-1" />
                {:else if field.type === 'textarea' || field.type === 'markdown'}
                  <Textarea
                    id="cf-{field.key}"
                    name={field.key}
                    class="mt-1"
                    placeholder={field.placeholder || ''}
                  />
                {:else}
                  <Input
                    id="cf-{field.key}"
                    name={field.key}
                    type={field.type === 'number' ? 'number' : 'text'}
                    class="mt-1"
                    placeholder={field.placeholder || ''}
                  />
                {/if}
              </div>
            {/each}
          </div>
        {/if}
        {#if createError}
          <p class="text-sm text-destructive">{createError}</p>
        {/if}
        <div class="flex gap-2">
          <Button type="submit">Create</Button>
          <Button type="button" variant="outline" onclick={() => (showCreate = false)}
            >Cancel</Button
          >
        </div>
      </form>
    </div>
  {/if}

  {#if canEdit && (layout === 'cards' || entities.length === 0)}
    <form class="mb-4 shrink-0" onsubmit={submitQuick}>
      <div class="relative">
        <Plus class="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
        <input
          name="name"
          type="text"
          autocomplete="off"
          bind:this={quickInput}
          bind:value={quickName}
          placeholder={entityType === 'character' || entityType === 'species'
            ? 'Quick add: type a name, or "Vess: cynical, smuggler", then press Enter'
            : `Quick add: type a name and press Enter`}
          aria-label="Quick add {ENTITY_LABELS[entityType].toLowerCase()}"
          class="w-full rounded-lg border border-dashed border-input bg-background py-2 pl-9 pr-3 text-sm focus:border-primary"
        />
      </div>
      {#if quickError}
        <p class="mt-1 text-xs text-destructive">{quickError}</p>
      {:else if quickAdded.length > 0}
        <p class="mt-1 text-xs text-muted-foreground">Added {quickAdded.join(', ')}</p>
      {/if}
    </form>
  {/if}

  {#if layout === 'cards'}
    <EntityCardList
      {entities}
      {canEdit}
      {emptyMessage}
      {entityHref}
      onDeleted={(trashId) => {
        showToast('Entity moved to trash', trashId);
        void invalidateAll();
      }}
    />
  {:else}
    <div class="flex min-h-0 flex-1 flex-col">
      <EntityGrid
        rows={gridRows}
        entities={allEntities}
        columns={shownColumns}
        sort={gridSort}
        onSort={toggleGridSort}
        onAddRow={addGridRow}
        projectId={page.params.id || ''}
        {route}
        {canEdit}
        {emptyMessage}
        refEntities={page.data?.refEntities || {}}
        {entityHref}
        onSaved={applySavedCell}
      />
    </div>
  {/if}
</div>

{#if toastVisible}
  <div
    class="fixed bottom-6 right-6 z-50 flex items-center gap-3 rounded-lg border border-border bg-card px-4 py-3 shadow-lg"
  >
    <span class="text-sm">{toastMessage}</span>
    <Button size="sm" onclick={undoDelete}>
      <Undo2 class="h-3 w-3" />
      Undo
    </Button>
    <button class="text-xs text-muted-foreground hover:text-foreground" onclick={cancelDelete}>
      Dismiss
    </button>
  </div>
{/if}
