// CSV import of entities: checking the column mapping, turning CSV rows into the rows the
// API takes, and naming the row, column and value behind every problem.
import type { ValidationIssue } from '$lib/api';
import { splitList, type FieldValue } from '$lib/api/entities';
import type { CsvImportResult, CsvRow } from '$lib/api/transfer';
import type { FieldDef } from '$lib/entityFields';
import { slugify } from '$lib/utils';
import { STATUS_OPTIONS } from '$lib/utils/entityGrid';

/** A field a CSV column can map to. */
export interface TargetField {
  key: string;
  label: string;
  type: FieldDef['type'];
}

export const NEW_FIELD = '__new__';

/** Keys every entity has, which a new field cannot take (as the API refuses them). */
export const BUILTIN_KEYS = [
  'id',
  'type',
  'slug',
  'created',
  'modified',
  'body',
  'name',
  'status',
  'tags'
];

export interface NewField {
  label: string;
  type: string;
}

export interface MappingCheck {
  /** Problems that stop the import, by CSV column (or '' for the mapping as a whole). */
  errors: Record<string, string>;
  /** What will happen that the person may not expect, by CSV column. */
  notes: Record<string, string>;
}

/** Problems with the column mapping, found before anything is sent. */
export function checkMapping(
  headers: string[],
  mapping: Record<string, string>,
  newFields: Record<string, NewField>,
  targetFields: TargetField[],
  canAddFields: boolean
): MappingCheck {
  const errors: Record<string, string> = {};
  const notes: Record<string, string> = {};
  const existing = new Map(targetFields.map((f) => [f.key, f]));
  const newKeys = new Map<string, string>(); // key -> first column that adds it

  for (const header of headers) {
    if (mapping[header] !== NEW_FIELD) continue;
    if (!canAddFields) {
      errors[header] =
        'Only the project owner can add fields. Map this column to a field or skip it.';
      continue;
    }
    const label = (newFields[header]?.label ?? '').trim();
    const key = slugify(label);
    if (!label || !key) {
      errors[header] = label
        ? `"${label}" has no letters or digits to make a field key from. Choose another label.`
        : 'Enter a label for the new field, or skip this column.';
    } else if (BUILTIN_KEYS.includes(key)) {
      const target = existing.get(key);
      errors[header] =
        `"${label}" can't be a new field: "${key}" is built in and used by every entity. ` +
        (target
          ? `Map this column to "${target.label}", choose a different label, or skip it.`
          : 'Choose a different label, or skip this column.');
    } else if (existing.has(key)) {
      notes[header] =
        `A field "${existing.get(key)!.label}" already exists, so this column fills it.`;
    } else if (newKeys.has(key)) {
      notes[header] = `Column "${newKeys.get(key)}" adds the same field, so both columns fill it.`;
    } else {
      newKeys.set(key, header);
    }
  }

  const resolved = new Set(
    headers.map((h) =>
      mapping[h] === NEW_FIELD ? slugify((newFields[h]?.label ?? '').trim()) : mapping[h]
    )
  );
  if (!resolved.has('name')) {
    errors[''] = 'Map a column to Name. Every row needs a name.';
  }
  return { errors, notes };
}

/** One problem with the import, tied to its place in the file. */
export interface ImportProblem {
  /** The CSV line, counting the header as line 1. */
  row: number;
  name: string;
  /** The CSV columns involved, if any. */
  columns: string[];
  message: string;
  /** True when the whole row was left out; false when only one value was. */
  skipped: boolean;
}

const TRUTHY = ['true', 'yes', 'y', '1', 'x', 'on'];
const FALSY = ['false', 'no', 'n', '0', '', 'off'];

function status(raw: string): string {
  const value = raw.trim().toLowerCase();
  const option = STATUS_OPTIONS.find((o) => o.value === value || o.label.toLowerCase() === value);
  return option ? option.value : value;
}

function quote(value: string): string {
  const short = value.length > 60 ? `${value.slice(0, 57)}...` : value;
  return `"${short}"`;
}

/**
 * One CSV row as the API takes it, with values typed by their fields. Several columns mapped
 * to one field are joined (tags are merged). A value that does not fit its field (a number
 * field holding "twelve") is left out and reported, rather than stored as the wrong type.
 */
export function toRow(
  row: Record<string, string>,
  line: number,
  resolved: Record<string, string>,
  types: Map<string, FieldDef['type']>,
  labels: Map<string, string>
): { row: CsvRow; problems: ImportProblem[] } {
  const mapped: Record<string, string> = Object.create(null);
  const sources: Record<string, string[]> = Object.create(null);
  const tags: string[] = [];
  let hasTags = false;
  for (const [header, key] of Object.entries(resolved)) {
    if (!key || key === NEW_FIELD || row[header] === undefined) continue;
    const value = row[header];
    (sources[key] ??= []).push(header);
    if (key === 'tags') {
      hasTags = true;
      tags.push(...splitList(value));
    } else if (mapped[key] !== undefined) {
      mapped[key] = `${mapped[key]} ${value}`.trim();
    } else {
      mapped[key] = value;
    }
  }
  const { id, name, body, status: rawStatus, ...rest } = mapped;
  const problems: ImportProblem[] = [];
  const fields: Record<string, FieldValue> = Object.create(null);
  for (const [key, raw] of Object.entries(rest)) {
    const type = types.get(key);
    const label = labels.get(key) ?? key;
    const left = (why: string) =>
      problems.push({
        row: line,
        name: (name ?? '').trim(),
        columns: sources[key] ?? [],
        message: `${quote(raw)} ${why}, so ${label} was left unchanged.`,
        skipped: false
      });
    if (type === 'tags') fields[key] = splitList(raw);
    else if (type === 'boolean') {
      const value = raw.trim().toLowerCase();
      if (TRUTHY.includes(value)) fields[key] = true;
      else if (FALSY.includes(value)) fields[key] = false;
      else left('is not yes or no');
    } else if (type === 'number') {
      const value = raw.trim();
      if (value === '') fields[key] = '';
      else if (!Number.isFinite(Number(value))) left('is not a number');
      else fields[key] = Number(value);
    } else fields[key] = raw;
  }
  return {
    row: {
      id: id?.trim() || undefined,
      name: name ?? '',
      body,
      tags: hasTags ? tags : undefined,
      status: rawStatus?.trim() ? status(rawStatus) : undefined,
      fields
    },
    problems
  };
}

/** The CSV columns mapped to a field key. */
export function columnsFor(resolved: Record<string, string>, key: string | null): string[] {
  if (!key) return [];
  return Object.entries(resolved)
    .filter(([, k]) => k === key)
    .map(([header]) => header);
}

/** The server's per-row errors, with their fields mapped back to CSV columns. */
export function serverProblems(
  errors: CsvImportResult['errors'],
  resolved: Record<string, string>
): ImportProblem[] {
  return errors.map((e) => ({
    row: e.row,
    name: e.name,
    columns: columnsFor(resolved, e.field),
    message: e.message,
    skipped: true
  }));
}

/**
 * A 422 for the whole import (the server took nothing) as problems at their rows. The
 * issue's location is ["rows", index, "name"] or ["rows", index, "fields", key, ...].
 */
export function rejectedProblems(
  issues: ValidationIssue[],
  rows: CsvRow[],
  resolved: Record<string, string>,
  labels: Map<string, string>
): ImportProblem[] {
  return issues.map((issue) => {
    const at = issue.loc.indexOf('rows');
    const index = at >= 0 ? issue.loc[at + 1] : undefined;
    if (typeof index !== 'number') {
      return { row: 0, name: '', columns: [], message: issue.msg, skipped: true };
    }
    let key = issue.loc[at + 2];
    if (key === 'fields') key = issue.loc[at + 3];
    const field = typeof key === 'string' ? key : null;
    const label = field ? (labels.get(field) ?? field) : '';
    return {
      row: index + 2,
      name: rows[index]?.name.trim() ?? '',
      columns: columnsFor(resolved, field),
      message: label ? `${label}: ${issue.msg}` : issue.msg,
      skipped: true
    };
  });
}
