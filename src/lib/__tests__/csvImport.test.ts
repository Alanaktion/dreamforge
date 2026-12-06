import { describe, expect, it } from 'vitest';
import {
  NEW_FIELD,
  checkMapping,
  rejectedProblems,
  serverProblems,
  toRow,
  type TargetField
} from '../csvImport';

const targets: TargetField[] = [
  { key: 'id', label: 'ID (for update matching)', type: 'text' },
  { key: 'name', label: 'Name', type: 'text' },
  { key: 'tags', label: 'Tags', type: 'tags' },
  { key: 'status', label: 'Status', type: 'text' },
  { key: 'body', label: 'Body', type: 'markdown' },
  { key: 'age', label: 'Age', type: 'number' }
];

describe('checkMapping', () => {
  it('flags a new field named after a built-in key at its column', () => {
    const { errors } = checkMapping(
      ['Name', 'Type'],
      { Name: 'name', Type: NEW_FIELD },
      { Type: { label: 'Type', type: 'text' } },
      targets,
      true
    );
    expect(Object.keys(errors)).toEqual(['Type']);
    expect(errors.Type).toContain('"Type"');
    expect(errors.Type).toContain('"type" is built in');
  });

  it('points a built-in key with a mapping target at that target', () => {
    const { errors } = checkMapping(
      ['Name', 'Status'],
      { Name: 'name', Status: NEW_FIELD },
      { Status: { label: 'Status', type: 'text' } },
      targets,
      true
    );
    expect(errors.Status).toContain('Map this column to "Status"');
  });

  it('requires a column mapped to name', () => {
    const { errors } = checkMapping(['Age'], { Age: 'age' }, {}, targets, true);
    expect(errors['']).toContain('Name');
  });

  it('still needs a name column when only new fields are mapped', () => {
    const { errors } = checkMapping(
      ['Title'],
      { Title: NEW_FIELD },
      { Title: { label: 'Title', type: 'text' } },
      targets,
      true
    );
    expect(errors['']).toBeDefined();
    expect(errors.Title).toBeUndefined();
  });

  it('flags an empty label and notes fields that already exist', () => {
    const { errors, notes } = checkMapping(
      ['Name', 'A', 'Years', 'B'],
      { Name: 'name', A: NEW_FIELD, Years: NEW_FIELD, B: NEW_FIELD },
      {
        A: { label: ' ', type: 'text' },
        Years: { label: 'Age', type: 'text' },
        B: { label: 'Age', type: 'text' }
      },
      targets,
      true
    );
    expect(errors.A).toContain('Enter a label');
    expect(notes.Years).toContain('"Age" already exists');
    expect(notes.B).toContain('"Age" already exists');
  });
});

describe('toRow', () => {
  const types = new Map(targets.map((t) => [t.key, t.type] as const));
  types.set('alive', 'boolean');
  const labels = new Map(targets.map((t) => [t.key, t.label]));
  labels.set('alive', 'Alive');
  const resolved = { N: 'name', S: 'status', Years: 'age', Alive: 'alive' };

  it('types values and accepts status labels', () => {
    const { row, problems } = toRow(
      { N: 'Ana', S: 'In Progress', Years: '30', Alive: 'Yes' },
      2,
      resolved,
      types,
      labels
    );
    expect(problems).toEqual([]);
    expect(row).toMatchObject({ name: 'Ana', status: 'wip', fields: { age: 30, alive: true } });
  });

  it('leaves out values that do not fit and names their row and column', () => {
    const { row, problems } = toRow(
      { N: 'Ana', S: '', Years: 'twelve', Alive: 'maybe' },
      7,
      resolved,
      types,
      labels
    );
    expect(row.fields).toEqual({});
    expect(problems).toEqual([
      {
        row: 7,
        name: 'Ana',
        columns: ['Years'],
        message: '"twelve" is not a number, so Age was left unchanged.',
        skipped: false
      },
      {
        row: 7,
        name: 'Ana',
        columns: ['Alive'],
        message: '"maybe" is not yes or no, so Alive was left unchanged.',
        skipped: false
      }
    ]);
  });
});

describe('toRow edge cases', () => {
  it('handles field keys named like Object properties and overflowing numbers', () => {
    const types = new Map<string, TargetField['type']>([
      ['constructor', 'text'],
      ['size', 'number']
    ]);
    const { row, problems } = toRow(
      { N: 'Ana', C: 'built', S: '1e309' },
      2,
      { N: 'name', C: 'constructor', S: 'size' },
      types,
      new Map([['size', 'Size']])
    );
    expect(row.fields.constructor).toBe('built');
    expect(problems.map((p) => p.message)).toEqual([
      '"1e309" is not a number, so Size was left unchanged.'
    ]);
  });
});

describe('server problems', () => {
  it('maps fields back to CSV columns', () => {
    const problems = serverProblems([{ row: 3, name: 'Dee', field: 'status', message: 'bad' }], {
      State: 'status',
      N: 'name'
    });
    expect(problems[0]).toMatchObject({ row: 3, columns: ['State'], skipped: true });
  });

  it('places validation issues at their rows', () => {
    const problems = rejectedProblems(
      [
        { loc: ['rows', 1, 'name'], msg: 'String should have at most 1000 characters' },
        { loc: ['rows', 0, 'fields', 'age'], msg: 'Bad' }
      ],
      [
        { name: 'Ana', fields: {} },
        { name: 'Ben', fields: {} }
      ],
      { N: 'name', Years: 'age' },
      new Map([
        ['name', 'Name'],
        ['age', 'Age']
      ])
    );
    expect(problems).toEqual([
      {
        row: 3,
        name: 'Ben',
        columns: ['N'],
        message: 'Name: String should have at most 1000 characters',
        skipped: true
      },
      { row: 2, name: 'Ana', columns: ['Years'], message: 'Age: Bad', skipped: true }
    ]);
  });
});
