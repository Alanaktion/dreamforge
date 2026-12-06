import { buildGridColumns, layoutRow } from '../entityGrid';
import {
  CELL_MAX,
  CELL_MIN,
  NAME_MIN,
  STATUS_WIDTH,
  columnOffsets,
  columnWidths,
  isCellRendered,
  rowStart,
  visibleColumns,
  visibleRows
} from '../gridVirtual';

const columns = buildGridColumns([
  { key: 'age', label: 'Age', type: 'number' },
  { key: 'bio', label: 'Biography', type: 'textarea' },
  { key: 'motto', label: 'Motto', type: 'text' }
]);
const measure = (text: string) => text.length * 8;

describe('columnWidths', () => {
  it('fits content between the limits', () => {
    const rows = [
      {
        name: 'Ana',
        status: 'draft',
        tags: ['a'],
        frontmatter: { age: 3, bio: 'x'.repeat(200), motto: 'Short' }
      }
    ];
    const widths = columnWidths(rows, columns, measure);
    const byKey = Object.fromEntries(columns.map((c, i) => [c.key, widths[i]]));
    expect(byKey.status).toBe(STATUS_WIDTH);
    expect(byKey.name).toBe(NAME_MIN);
    expect(byKey.age).toBe(CELL_MIN);
    expect(byKey.bio).toBe(CELL_MAX);
    expect(byKey.motto).toBeGreaterThan(CELL_MIN);
    expect(byKey.motto).toBeLessThan(CELL_MAX);
  });
});

describe('visibleColumns', () => {
  const offsets = columnOffsets([40, 200, 100, 100, 100, 100, 100, 100, 100, 100]);

  it('always starts after the sticky columns', () => {
    expect(visibleColumns(offsets, 0, 500, 0)).toEqual([2, 5]);
  });

  it('follows the horizontal scroll, with overscan', () => {
    expect(visibleColumns(offsets, 300, 500, 0)).toEqual([5, 8]);
    expect(visibleColumns(offsets, 300, 500, 1)).toEqual([4, 9]);
    expect(visibleColumns(offsets, 5000, 500, 0)).toEqual([9, 10]);
  });
});

describe('visibleRows', () => {
  it('covers the viewport plus overscan, clamped to the rows', () => {
    expect(visibleRows(100, 36, 0, 360, 2)).toEqual([0, 12]);
    expect(visibleRows(100, 36, 720, 360, 2)).toEqual([18, 32]);
    expect(visibleRows(100, 36, 99999, 360, 2)).toEqual([100, 100]);
    expect(visibleRows(0, 36, 0, 360)).toEqual([0, 0]);
  });
});

describe('rowStart', () => {
  it('reaches back to a cell whose text spills into view', () => {
    const row = { name: 'A', status: 'draft', tags: [], frontmatter: { bio: 'long text' } };
    const cells = layoutRow(row, columns);
    const bio = columns.findIndex((c) => c.key === 'bio');
    expect(rowStart(cells, bio + 1)).toBe(bio);
    expect(rowStart(cells, bio)).toBe(bio);
  });

  it('stops at a filled cell that does not reach', () => {
    const row = {
      name: 'A',
      status: 'draft',
      tags: [],
      frontmatter: { age: 4, bio: 'x', motto: 'y' }
    };
    const cells = layoutRow(row, columns);
    expect(rowStart(cells, columns.length - 1)).toBe(columns.length - 1);
  });
});

describe('isCellRendered', () => {
  it('counts sticky cells, cells in view, and a spill owner left of the view', () => {
    const row = { name: 'A', status: 'draft', tags: [], frontmatter: { bio: 'long text' } };
    const cells = layoutRow(row, columns);
    const bio = columns.findIndex((c) => c.key === 'bio');
    const end = columns.length;
    expect(isCellRendered(cells, 0, bio + 1, end)).toBe(true);
    expect(isCellRendered(cells, bio, bio + 1, end)).toBe(true);
    expect(isCellRendered(cells, bio - 1, bio + 1, end)).toBe(false);
    expect(isCellRendered(cells, bio + 1, bio + 1, end)).toBe(true);
  });
});
