<script lang="ts">
  import { ApiError } from '$lib/api';
  import { cellValue, updateEntity } from '$lib/api/entities';
  import { routeToEntityType } from '$lib/utils/entityTypes';
  import { tick } from 'svelte';
  import EntityGridCell from '$lib/components/EntityGridCell.svelte';
  import EntityGridPanel from '$lib/components/EntityGridPanel.svelte';
  import {
    getCellValue,
    toEditString,
    layoutRow,
    parseClipboardGrid,
    normalizePastedValue,
    pasteProblem,
    type GridColumn,
    type SortDirection
  } from '$lib/utils/entityGrid';
  import { ArrowUp, ArrowDown, Plus, X } from '@lucide/svelte';
  import { scrollTracker } from '$lib/utils/gridDom';
  import {
    columnOffsets,
    columnWidths,
    isCellRendered,
    MODIFIED_WIDTH,
    rowStart,
    STICKY_COLUMNS,
    visibleColumns,
    visibleRows,
    type TextStyle
  } from '$lib/utils/gridVirtual';
  import { cn, formatDate } from '$lib/utils';

  let {
    rows,
    entities,
    columns,
    projectId,
    route,
    canEdit = false,
    refEntities = {},
    emptyMessage = 'Nothing here yet.',
    entityHref,
    onSaved,
    sort = null,
    onSort,
    onAddRow
  }: {
    /** Rows currently visible (search-filtered). */
    rows: Record<string, any>[];
    /** Every loaded entity — panel lookups and @-mention autocomplete. */
    entities: Record<string, any>[];
    columns: GridColumn[];
    projectId: string;
    route: string;
    canEdit?: boolean;
    refEntities?: Record<string, { id: string; name: string; primaryImageUrl?: string | null }[]>;
    emptyMessage?: string;
    entityHref: (entity: Record<string, any>) => string;
    onSaved: (entityId: string, column: GridColumn, raw: string, revision?: string) => void;
    sort?: { key: string; dir: SortDirection } | null;
    onSort?: (key: string) => void;
    /** Resolves to an error message, or null once the row exists. */
    onAddRow?: (name: string) => Promise<string | null>;
  } = $props();

  // `activeCell` is the spreadsheet cursor, `editing` means an inline editor is open.
  let activeCell = $state<{ row: number; col: number } | null>(null);
  let editing = $state(false);
  let editSeed = $state('');
  let panelTarget = $state<{ entityId: string; colIndex: number } | null>(null);
  let gridEl = $state<HTMLElement | null>(null);
  let gridError = $state('');
  let gridProblems = $state<string[]>([]);
  let gridNotice = $state('');
  let addName = $state('');
  let addError = $state('');
  let addInput = $state<HTMLInputElement | null>(null);

  let scrollTop = $state(0);
  let scrollLeft = $state(0);
  let viewportWidth = $state(1200);
  let viewportHeight = $state(800);
  let rowHeight = $state(36);
  let headerHeight = $state(36);

  const textWidths = new Map<string, number>();
  let canvas: CanvasRenderingContext2D | null = null;
  let fontFamily = $state('');

  function measure(text: string, style: TextStyle) {
    const key = `${fontFamily}\u0000${style}\u0000${text}`;
    let width = textWidths.get(key);
    if (width !== undefined) return width;
    if (!canvas) canvas = document.createElement('canvas').getContext('2d');
    if (canvas) {
      canvas.font =
        style === 'badge'
          ? `500 12px ${fontFamily}`
          : `${style === 'header' ? 500 : 400} 14px ${fontFamily}`;
      width = canvas.measureText(text).width;
    } else {
      width = text.length * (style === 'badge' ? 7 : 8);
    }
    textWidths.set(key, width);
    return width;
  }

  let widths = $derived(fontFamily ? columnWidths(rows, columns, measure) : columns.map(() => 120));
  let offsets = $derived(columnOffsets(widths));
  let modifiedWidth = $derived(
    Math.max(MODIFIED_WIDTH, viewportWidth - offsets[offsets.length - 1])
  );
  let tableWidth = $derived(offsets[offsets.length - 1] + modifiedWidth);
  let colRange = $derived(visibleColumns(offsets, scrollLeft, viewportWidth));
  let rowRange = $derived(
    visibleRows(rows.length, rowHeight, Math.max(0, scrollTop - headerHeight), viewportHeight)
  );
  let shownRows = $derived(rows.slice(rowRange[0], rowRange[1]));
  let stickyCols = $derived(columns.slice(0, STICKY_COLUMNS).map((_, i) => i));
  let activeShown = $derived.by(() => {
    if (!activeCell || activeCell.row < rowRange[0] || activeCell.row >= rowRange[1]) return false;
    let cells = layoutRow(rows[activeCell.row], columns);
    return isCellRendered(cells, activeCell.col, colRange[0], colRange[1]);
  });

  function rangeFrom(start: number) {
    let out: number[] = [];
    for (let col = start; col < colRange[1]; col++) out.push(col);
    return out;
  }

  function spillWidth(col: number, count: number) {
    return offsets[Math.min(col + count + 1, widths.length)] - offsets[col];
  }

  function onGridScroll() {
    if (!gridEl) return;
    scrollTop = gridEl.scrollTop;
    scrollLeft = gridEl.scrollLeft;
  }

  $effect(() => {
    if (!gridEl) return;
    let el = gridEl;
    fontFamily = getComputedStyle(el).fontFamily;
    let observer = new ResizeObserver(() => {
      viewportWidth = el.clientWidth;
      viewportHeight = el.clientHeight;
    });
    observer.observe(el);
    return () => observer.disconnect();
  });

  $effect(() => {
    void shownRows.length;
    if (!gridEl) return;
    let row = gridEl.querySelector<HTMLElement>('tbody tr[data-row]');
    let head = gridEl.querySelector<HTMLElement>('thead');
    if (row && row.offsetHeight > 0) rowHeight = row.offsetHeight;
    if (head && head.offsetHeight > 0) headerHeight = head.offsetHeight;
  });

  function revealCell(row: number, col: number) {
    if (!gridEl) return;
    let top = headerHeight + row * rowHeight;
    if (top - headerHeight < gridEl.scrollTop) gridEl.scrollTop = top - headerHeight;
    else if (top + rowHeight > gridEl.scrollTop + gridEl.clientHeight)
      gridEl.scrollTop = top + rowHeight - gridEl.clientHeight;
    if (col >= STICKY_COLUMNS) {
      let sticky = offsets[STICKY_COLUMNS];
      if (offsets[col] - sticky < gridEl.scrollLeft) gridEl.scrollLeft = offsets[col] - sticky;
      else if (offsets[col + 1] > gridEl.scrollLeft + gridEl.clientWidth)
        gridEl.scrollLeft = offsets[col + 1] - gridEl.clientWidth;
    }
    onGridScroll();
  }

  let panelEntity = $derived(
    panelTarget ? entities.find((e) => e.id === panelTarget!.entityId) : null
  );

  /** Persist one cell to the server, then let the page patch the row optimistically.
   * Resolves to null once saved (or unchanged), else to what went wrong. */
  async function trySave(entityId: string, column: GridColumn, raw: string) {
    const current = toEditString(
      getCellValue(entities.find((e) => e.id === entityId) || {}, column.key)
    );
    if (current === raw) return null;

    const entity = entities.find((e) => e.id === entityId);
    try {
      if (column.key === 'name' && !raw.trim()) throw new ApiError(400, 'Name cannot be empty');
      const type = column.key === 'tags' ? 'tags' : column.type;
      const saved = await updateEntity(
        projectId,
        entity?.type ?? routeToEntityType(route)!,
        entityId,
        { fields: { [column.key]: cellValue(type, raw) } },
        entity?.revision ?? ''
      );
      onSaved(entityId, column, raw, saved.revision);
      return null;
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409)
        return 'It changed elsewhere, so the edit was not saved. Copy it, then reload the page before retrying.';
      return cause instanceof ApiError ? cause.message : 'Could not reach the server.';
    }
  }

  function where(entityId: string, column: GridColumn) {
    const name = entities.find((e) => e.id === entityId)?.name;
    return name ? `${column.label} of "${name}"` : column.label;
  }

  async function saveCell(entityId: string, column: GridColumn, raw: string) {
    const problem = await trySave(entityId, column, raw);
    gridError = problem ? `Could not save ${where(entityId, column)}: ${problem}` : '';
    gridProblems = [];
    return !problem;
  }

  function notify(message: string) {
    gridNotice = message;
    setTimeout(() => (gridNotice = ''), 3500);
  }

  async function submitAddRow() {
    const name = addName.trim();
    if (!name || !onAddRow) return;
    const error = await onAddRow(name);
    if (error) {
      addError = error;
      return;
    }
    addError = '';
    addName = '';
    addInput?.focus();
  }

  function onCopy(e: ClipboardEvent) {
    if (editing || !activeCell) return;
    if ((e.target as HTMLElement | null)?.closest('input, textarea')) return;
    const entity = rows[activeCell.row];
    if (!entity) return;
    e.preventDefault();
    e.clipboardData?.setData(
      'text/plain',
      toEditString(getCellValue(entity, columns[activeCell.col].key))
    );
  }

  async function onPaste(e: ClipboardEvent) {
    if (editing || !activeCell || !canEdit || panelTarget) return;
    if ((e.target as HTMLElement | null)?.closest('input, textarea')) return;
    const text = e.clipboardData?.getData('text/plain') ?? '';
    if (!text) return;
    e.preventDefault();

    const matrix = parseClipboardGrid(text);
    const start = activeCell;
    gridError = '';
    gridProblems = [];
    let applied = 0;
    let outside = 0;
    const problems: string[] = [];
    for (let r = 0; r < matrix.length; r++) {
      const entity = rows[start.row + r];
      if (!entity) {
        outside += matrix[r].length;
        continue;
      }
      for (let c = 0; c < matrix[r].length; c++) {
        const column = columns[start.col + c];
        if (!column) {
          outside++;
          continue;
        }
        const value = normalizePastedValue(column, matrix[r][c]);
        const problem =
          value === null
            ? pasteProblem(column, matrix[r][c])
            : await trySave(entity.id, column, value);
        if (problem) problems.push(`${where(entity.id, column)}: ${problem}`);
        else applied++;
      }
    }
    const pasted = `Pasted ${applied} ${applied === 1 ? 'cell' : 'cells'}`;
    const past =
      outside > 0
        ? ` ${outside} ${outside === 1 ? 'cell fell' : 'cells fell'} outside the grid and ${outside === 1 ? 'was' : 'were'} skipped.`
        : '';
    if (problems.length) {
      gridError = `${pasted}.${past} ${problems.length} could not be saved:`;
      gridProblems = problems;
    } else {
      gridError = '';
      gridProblems = [];
      notify(`${pasted}.${past}`);
    }
  }

  async function fillDown() {
    if (!canEdit || !activeCell || activeCell.row === 0) return;
    const column = columns[activeCell.col];
    const above = rows[activeCell.row - 1];
    const entity = rows[activeCell.row];
    if (!above || !entity || column.key === 'name') return;
    await saveCell(entity.id, column, toEditString(getCellValue(above, column.key)));
  }

  function moveActive(dRow: number, dCol: number) {
    if (!activeCell) return;
    const row = Math.min(Math.max(activeCell.row + dRow, 0), rows.length - 1);
    const col = Math.min(Math.max(activeCell.col + dCol, 0), columns.length - 1);
    activeCell = { row, col };
  }

  function beginEdit(seed: string) {
    if (!canEdit || !activeCell) return;
    const column = columns[activeCell.col];
    if (column.panelOnly) {
      openPanel(activeCell.row, activeCell.col);
      return;
    }
    if (column.type === 'boolean') return;
    editSeed = seed;
    editing = true;
  }

  function openPanel(row: number, col: number) {
    if (!canEdit) return;
    const entity = rows[row];
    if (!entity) return;
    editing = false;
    panelTarget = { entityId: entity.id, colIndex: col };
  }

  function closePanel() {
    panelTarget = null;
    focusActiveCell();
  }

  /** Commit by coordinates: a cell can be edited straight from a click, without being active first. */
  function commitCell(
    row: number,
    col: number,
    raw: string,
    move: 'down' | 'right' | 'left' | 'none'
  ) {
    const entity = rows[row];
    const column = columns[col];
    editing = false;
    activeCell = { row, col };
    if (entity && column) saveCell(entity.id, column, raw);
    // A blur from scrolling the editor out of view must not scroll back to it.
    if (move === 'none' && !activeShown) return;

    if (move === 'down') moveActive(1, 0);
    else if (move === 'right') moveActive(0, 1);
    else if (move === 'left') moveActive(0, -1);
    focusActiveCell();
  }

  function focusActiveCell() {
    if (activeCell) revealCell(activeCell.row, activeCell.col);
    tick().then(() => {
      if (editing || !activeCell || !gridEl) return;
      const el = gridEl.querySelector<HTMLElement>(
        `[data-cell="${activeCell.row}-${activeCell.col}"]`
      );
      el?.focus({ preventScroll: true });
    });
  }

  function onGridKeydown(e: KeyboardEvent) {
    if (!activeCell || editing || panelTarget) return;
    const column = columns[activeCell.col];
    const entity = rows[activeCell.row];

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'd') {
      e.preventDefault();
      fillDown();
      return;
    }

    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault();
        if (activeCell.row === rows.length - 1 && onAddRow && canEdit) {
          addInput?.focus();
          return;
        }
        moveActive(1, 0);
        break;
      case 'ArrowUp':
        e.preventDefault();
        moveActive(-1, 0);
        break;
      case 'ArrowRight':
        e.preventDefault();
        moveActive(0, 1);
        break;
      case 'ArrowLeft':
        e.preventDefault();
        moveActive(0, -1);
        break;
      case 'Tab':
        if (
          (e.shiftKey && activeCell.row === 0 && activeCell.col <= 1) ||
          (!e.shiftKey &&
            activeCell.row === rows.length - 1 &&
            activeCell.col === columns.length - 1)
        )
          return;
        e.preventDefault();
        if (
          !e.shiftKey &&
          activeCell.col === columns.length - 1 &&
          activeCell.row < rows.length - 1
        ) {
          activeCell = { row: activeCell.row + 1, col: Math.min(1, columns.length - 1) };
        } else if (e.shiftKey && activeCell.col <= 1 && activeCell.row > 0) {
          activeCell = { row: activeCell.row - 1, col: columns.length - 1 };
        } else {
          moveActive(0, e.shiftKey ? -1 : 1);
        }
        break;
      case 'Enter':
      case 'F2':
        e.preventDefault();
        beginEdit(toEditString(getCellValue(entity, column.key)));
        break;
      case 'Escape':
        activeCell = null;
        return;
      case ' ':
        if (canEdit && column.type === 'boolean') {
          e.preventDefault();
          const on = getCellValue(entity, column.key) === true;
          saveCell(entity.id, column, on ? 'false' : 'true');
        }
        return;
      case 'Delete':
      case 'Backspace':
        if (canEdit && !column.panelOnly && column.key !== 'name') {
          e.preventDefault();
          saveCell(entity.id, column, column.type === 'boolean' ? 'false' : '');
        }
        return;
      default:
        // A bare printable character starts editing, seeded with what was typed.
        if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
          e.preventDefault();
          beginEdit(e.key);
        }
        return;
    }
    focusActiveCell();
  }

  // Keep the cursor in bounds when rows are filtered or columns are hidden.
  $effect(() => {
    if (activeCell && (activeCell.row >= rows.length || activeCell.col >= columns.length)) {
      activeCell =
        rows.length && columns.length
          ? {
              row: Math.min(activeCell.row, rows.length - 1),
              col: Math.min(activeCell.col, columns.length - 1)
            }
          : null;
    }
  });
</script>

<p class="mb-2 text-xs text-muted-foreground">
  Click a cell, then use arrow keys to move. Type or press Enter to edit, Enter/Tab to commit,
  Escape to cancel, Space to toggle checkboxes, Delete to clear. Ctrl/⌘+D fills down, and you can
  paste cells copied from a spreadsheet. Click a column header to sort.
</p>
<div
  class="max-h-[calc(100dvh-8rem)] overflow-auto rounded-lg border border-border"
  use:scrollTracker
  bind:this={gridEl}
  onscroll={onGridScroll}
>
  {#if rows.length === 0}
    <p class="py-12 text-center text-muted-foreground">{emptyMessage}</p>
  {:else}
    <table
      role="grid"
      aria-label="Entries. Use arrow keys to move, Enter to edit, Escape to cancel."
      aria-rowcount={rows.length + 1}
      aria-colcount={columns.length + 1}
      class="table-fixed border-separate border-spacing-0 text-sm"
      style="width: {tableWidth}px; --grid-col0: {widths[0] ?? 0}px"
      onkeydown={onGridKeydown}
      oncopy={onCopy}
      onpaste={onPaste}
    >
      <colgroup>
        {#each widths as width, col (col)}
          <col style="width: {width}px" />
        {/each}
        <col style="width: {modifiedWidth}px" />
      </colgroup>
      <thead class="sticky top-0 z-20 bg-background">
        <tr class="bg-muted/40" aria-rowindex={1}>
          {#each [...stickyCols, ...rangeFrom(colRange[0])] as col (col)}
            {@const column = columns[col]}
            {#if col === colRange[0] && col > STICKY_COLUMNS}
              <th
                colspan={col - STICKY_COLUMNS}
                class="border-b border-border bg-muted/40"
                aria-hidden="true"
              ></th>
            {/if}
            <th
              aria-colindex={col + 1}
              class={cn(
                'overflow-hidden border-b border-border px-2 py-1.5 text-left font-medium whitespace-nowrap bg-muted/40',
                col < STICKY_COLUMNS && 'sticky z-10 backdrop-blur-md',
                activeCell?.col === col && 'bg-primary/10 text-foreground'
              )}
              style={col === 0 ? 'left: 0' : col === 1 ? 'left: var(--grid-col0, 4rem)' : undefined}
            >
              <button
                type="button"
                class="flex max-w-full items-center gap-1 hover:text-foreground"
                aria-label="Sort by {column.label}"
                title={column.label}
                onclick={() => onSort?.(column.key)}
              >
                {#if col === 0}
                  <span class="sr-only">{column.label}</span>
                {:else}
                  <span class="truncate">{column.label}</span>
                {/if}
                {#if sort?.key === column.key}
                  {#if sort.dir === 'asc'}
                    <ArrowUp class="h-3 w-3 shrink-0" />
                  {:else}
                    <ArrowDown class="h-3 w-3 shrink-0" />
                  {/if}
                {/if}
              </button>
            </th>
          {/each}
          {#if colRange[1] < columns.length}
            <th
              colspan={columns.length - colRange[1]}
              class="border-b border-border bg-muted/40"
              aria-hidden="true"
            ></th>
          {/if}
          <th
            aria-colindex={columns.length + 1}
            class="border-b border-border px-2 py-1.5 text-left font-medium text-muted-foreground bg-muted/40"
          >
            Modified
          </th>
        </tr>
      </thead>
      <tbody>
        {#if rowRange[0] > 0}
          <tr aria-hidden="true" style="height: {rowRange[0] * rowHeight}px">
            <td colspan={columns.length + 1}></td>
          </tr>
        {/if}
        {#each shownRows as entity, index (entity.id)}
          {@const row = rowRange[0] + index}
          {@const cells = layoutRow(entity, columns)}
          {@const start = rowStart(cells, colRange[0])}
          <tr class="group/row hover:bg-muted/20" data-row={row} aria-rowindex={row + 2}>
            {#each [...stickyCols, ...rangeFrom(start)] as col (col)}
              {@const column = columns[col]}
              {@const isActive = activeCell?.row === row && activeCell?.col === col}
              {@const isRowHeader = col === 1 && activeCell?.row === row}
              {@const isEditing = isActive && editing}
              {@const hasEditor = isEditing && column.key !== 'status'}
              {@const spillCount = hasEditor ? 0 : cells[col].spill}
              {#if col === start && col > STICKY_COLUMNS}
                <td
                  colspan={col - STICKY_COLUMNS}
                  class="border-b border-border p-0"
                  aria-hidden="true"
                ></td>
              {/if}
              <td
                role="gridcell"
                aria-colindex={col + 1}
                tabindex={isActive ||
                (!activeShown && index === 0 && col === Math.min(1, columns.length - 1))
                  ? 0
                  : -1}
                data-cell="{row}-{col}"
                class={cn(
                  'group/cell h-9 border-b border-border p-0 align-middle focus:outline-none',
                  hasEditor || spillCount > 0 ? 'overflow-visible' : 'overflow-hidden',
                  col < STICKY_COLUMNS ? 'sticky z-10 backdrop-blur-md' : 'relative',
                  col < STICKY_COLUMNS &&
                    (isRowHeader ? 'bg-primary/10' : 'bg-background group-hover/row:bg-muted/20'),
                  isActive && !hasEditor && 'ring-2 ring-inset ring-primary'
                )}
                style={col === 0
                  ? 'left: 0'
                  : col === 1
                    ? 'left: var(--grid-col0, 4rem)'
                    : undefined}
                onclick={() => (activeCell = { row, col })}
                onfocus={() => {
                  if (!isActive) activeCell = { row, col };
                }}
                ondblclick={() => beginEdit(toEditString(getCellValue(entity, column.key)))}
              >
                <div
                  class={cn(
                    'flex h-full items-center gap-1 overflow-hidden whitespace-nowrap px-2',
                    (hasEditor || spillCount > 0) && 'absolute inset-y-0 left-0 w-max',
                    hasEditor && 'z-30 overflow-visible px-0'
                  )}
                  style={spillCount > 0
                    ? col < STICKY_COLUMNS
                      ? `max-width: max(${widths[col]}px, calc(${spillWidth(col, spillCount)}px - var(--grid-scroll-x, 0px)))`
                      : `max-width: ${spillWidth(col, spillCount)}px`
                    : undefined}
                >
                  <EntityGridCell
                    {entity}
                    {column}
                    {canEdit}
                    editing={isEditing}
                    {editSeed}
                    covered={cells[col].covered}
                    refOptions={refEntities[column.entityType || ''] || []}
                    href={entityHref(entity)}
                    onCommit={(raw, move) => commitCell(row, col, raw, move)}
                    onEvicted={(raw) => {
                      editing = false;
                      saveCell(entity.id, column, raw);
                    }}
                    onCancel={() => {
                      editing = false;
                      focusActiveCell();
                    }}
                    onOpenPanel={() => openPanel(row, col)}
                  />
                </div>
              </td>
            {/each}
            {#if colRange[1] < columns.length}
              <td
                colspan={columns.length - colRange[1]}
                class="border-b border-border p-0"
                aria-hidden="true"
              ></td>
            {/if}
            <td
              aria-colindex={columns.length + 1}
              class="overflow-hidden border-b border-border px-2 py-1 text-xs text-muted-foreground whitespace-nowrap"
            >
              {formatDate(entity.modifiedAt)}
            </td>
          </tr>
        {/each}
        {#if rowRange[1] < rows.length}
          <tr aria-hidden="true" style="height: {(rows.length - rowRange[1]) * rowHeight}px">
            <td colspan={columns.length + 1}></td>
          </tr>
        {/if}
        {#if canEdit && onAddRow}
          <tr>
            <td colspan={columns.length + 1} class="p-0">
              <div class="sticky left-0" style="width: {viewportWidth}px">
                <Plus
                  class="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                />
                <input
                  bind:this={addInput}
                  bind:value={addName}
                  type="text"
                  autocomplete="off"
                  aria-label="Add row"
                  placeholder="Add a row: type a name and press Enter"
                  class="h-9 w-full bg-transparent pl-9 pr-3 text-sm outline-none placeholder:text-muted-foreground/70 focus:bg-muted/30"
                  onkeydown={(e) => {
                    e.stopPropagation();
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      submitAddRow();
                    } else if (e.key === 'ArrowUp' && rows.length > 0) {
                      e.preventDefault();
                      activeCell = { row: rows.length - 1, col: Math.min(1, columns.length - 1) };
                      focusActiveCell();
                    }
                  }}
                />
              </div>
              {#if addError}
                <p class="px-3 pb-1 text-xs text-destructive">{addError}</p>
              {/if}
            </td>
          </tr>
        {/if}
      </tbody>
    </table>
  {/if}
</div>

{#if panelTarget && panelEntity}
  {#key panelTarget.entityId + ':' + panelTarget.colIndex}
    <EntityGridPanel
      entity={panelEntity}
      column={columns[panelTarget.colIndex]}
      entities={entities as { id: string; type: string; name: string; status?: string }[]}
      onSave={(raw) => {
        saveCell(panelTarget!.entityId, columns[panelTarget!.colIndex], raw);
        closePanel();
      }}
      onClose={closePanel}
    />
  {/key}
{/if}

{#if gridNotice && !gridError}
  <div
    class="fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-lg border border-border bg-card px-4 py-2 text-sm shadow-lg"
    role="status"
  >
    {gridNotice}
  </div>
{/if}

{#if gridError}
  <div
    class="fixed bottom-6 left-1/2 z-50 flex max-w-[min(42rem,calc(100vw-2rem))] -translate-x-1/2 items-start gap-3 rounded-lg border border-destructive/40 bg-card px-4 py-2 text-sm text-destructive shadow-lg"
    role="alert"
  >
    <div class="min-w-0">
      <p>{gridError}</p>
      {#if gridProblems.length}
        <ul class="mt-1 max-h-48 list-disc space-y-0.5 overflow-auto pl-5 text-xs">
          {#each gridProblems as problem, index (index)}
            <li>{problem}</li>
          {/each}
        </ul>
      {/if}
    </div>
    <button
      type="button"
      class="shrink-0 text-muted-foreground hover:text-foreground"
      aria-label="Dismiss"
      onclick={() => {
        gridError = '';
        gridProblems = [];
      }}
    >
      <X class="h-4 w-4" />
    </button>
  </div>
{/if}
