import {
  getCellValue,
  toEditString,
  type CellLayout,
  type GridColumn
} from '$lib/utils/entityGrid';

export const STATUS_WIDTH = 40;
export const NAME_MIN = 192;
export const NAME_MAX = 288;
export const CELL_MIN = 72;
export const CELL_MAX = 224;
export const MODIFIED_WIDTH = 128;

const PADDING = 16;
const ICON = 24;
const BADGE_PADDING = 18;
const GAP = 4;
const MEASURED_CHARS = 48;

export type TextStyle = 'cell' | 'header' | 'badge';
export type Measure = (text: string, style: TextStyle) => number;

function cellWidth(entity: Record<string, any>, column: GridColumn, measure: Measure): number {
  const value = getCellValue(entity, column.key);
  if (column.type === 'boolean') return PADDING + 16;
  if (column.type === 'tags' || Array.isArray(value)) {
    if (!Array.isArray(value) || value.length === 0) return PADDING + measure('—', 'cell');
    let width = PADDING;
    for (const tag of value.slice(0, 3))
      width += measure(String(tag), 'badge') + BADGE_PADDING + GAP;
    if (value.length > 3) width += measure(`+${value.length - 3}`, 'badge');
    return width;
  }
  const text = toEditString(value).slice(0, MEASURED_CHARS);
  let width = PADDING + measure(text || '—', 'cell');
  if (column.key === 'name' || column.type === 'entityRef') width += ICON;
  if (column.panelOnly) width += ICON;
  return width;
}

export function columnWidths(
  rows: Record<string, any>[],
  columns: GridColumn[],
  measure: Measure
): number[] {
  return columns.map((column) => {
    if (column.key === 'status') return STATUS_WIDTH;
    let widest = PADDING + ICON + measure(column.label, 'header');
    for (const row of rows) {
      widest = Math.max(widest, cellWidth(row, column, measure));
      if (widest >= (column.key === 'name' ? NAME_MAX : CELL_MAX)) break;
    }
    const [min, max] = column.key === 'name' ? [NAME_MIN, NAME_MAX] : [CELL_MIN, CELL_MAX];
    return Math.ceil(Math.min(max, Math.max(min, widest)));
  });
}

/** Left edge of each column, then the total width. */
export function columnOffsets(widths: number[]): number[] {
  const offsets = [0];
  for (const width of widths) offsets.push(offsets[offsets.length - 1] + width);
  return offsets;
}

export const STICKY_COLUMNS = 2;

/**
 * The scrolling columns in view, as [start, end) indices. The sticky columns are always
 * rendered, so the range never starts before them.
 */
export function visibleColumns(
  offsets: number[],
  scrollLeft: number,
  viewportWidth: number,
  overscan = 2
): [number, number] {
  const count = offsets.length - 1;
  const sticky = Math.min(STICKY_COLUMNS, count);
  if (count <= sticky) return [sticky, sticky];
  const left = scrollLeft + offsets[sticky];
  const right = scrollLeft + viewportWidth;
  let start = sticky;
  while (start < count - 1 && offsets[start + 1] <= left) start++;
  let end = start;
  while (end < count && offsets[end] < right) end++;
  return [Math.max(sticky, start - overscan), Math.min(count, end + overscan)];
}

export function visibleRows(
  count: number,
  rowHeight: number,
  scrollTop: number,
  viewportHeight: number,
  overscan = 8
): [number, number] {
  if (count === 0 || rowHeight <= 0) return [0, 0];
  const start = Math.floor(scrollTop / rowHeight);
  const end = Math.ceil((scrollTop + viewportHeight) / rowHeight);
  return [Math.min(count, Math.max(0, start - overscan)), Math.min(count, end + overscan)];
}

/**
 * Where a row's rendered cells begin: an earlier, off-screen cell whose text spills into
 * view is rendered too, so the overflow does not vanish while scrolling.
 */
export function rowStart(cells: CellLayout[], start: number): number {
  for (let col = start - 1; col >= STICKY_COLUMNS; col--) {
    if (cells[col].spill > 0 && col + cells[col].spill >= start) return col;
    if (!cells[col].covered) return start;
  }
  return start;
}

/** Whether a row renders the cell, given the scrolling columns in view as [start, end). */
export function isCellRendered(cells: CellLayout[], col: number, start: number, end: number) {
  return col < STICKY_COLUMNS || (col >= rowStart(cells, start) && col < end);
}
