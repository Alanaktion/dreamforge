<script lang="ts">
  import { page } from '$app/state';
  import { goto, invalidateAll } from '$app/navigation';
  import { api, ApiError } from '$lib/api';
  import { csvUrl, importCsvRows } from '$lib/api/transfer';
  import { parseCSVWithHeaders } from '$lib/csv';
  import {
    NEW_FIELD,
    checkMapping,
    rejectedProblems,
    serverProblems,
    toRow,
    type ImportProblem,
    type NewField
  } from '$lib/csvImport';
  import { ENTITY_PLURAL } from '$lib/entityFields';
  import type { EntityType } from '$lib/types';
  import { slugify } from '$lib/utils';
  import { ArrowLeft, Upload } from '@lucide/svelte';
  import { Button } from '$lib/components/ui/button';
  import {
    Select,
    SelectContent,
    SelectItem,
    SelectTrigger,
    SelectValue
  } from '$lib/components/ui/select';
  import type { TargetField } from './+page';

  const FIELD_TYPE_OPTIONS = [
    { value: 'text', label: 'Text' },
    { value: 'textarea', label: 'Text (long)' },
    { value: 'number', label: 'Number' },
    { value: 'tags', label: 'Tags' },
    { value: 'boolean', label: 'Boolean' },
    { value: 'date', label: 'Date' },
    { value: 'markdown', label: 'Markdown' }
  ];
  const MAX_ROWS = 5000;
  const SHOWN_PROBLEMS = 200;

  interface Outcome {
    created: number;
    updated: number;
    problems: ImportProblem[];
    rejected: boolean;
  }

  let csvHeaders = $state<string[]>([]);
  let preview = $state<Record<string, string>[]>([]);
  let rows = $state<Record<string, string>[]>([]);
  let mapping = $state<Record<string, string>>({});
  let newFields = $state<Record<string, NewField>>({});
  let outcome = $state<Outcome | null>(null);
  let uploading = $state(false);
  let error = $state<string | null>(null);
  let fieldErrors = $state<Record<string, string>>({});
  let attempted = $state(false);

  let projectId = $derived(page.params.id ?? '');
  let route = $derived((page.data?.route as string) ?? '');
  let targetFields = $derived((page.data?.targetFields ?? []) as TargetField[]);
  // Only the owner can add fields (as on the settings page).
  let canAddFields = $derived(page.data?.role === 'owner');
  let check = $derived(checkMapping(csvHeaders, mapping, newFields, targetFields, canAddFields));
  let columnErrors = $derived({ ...check.errors, ...fieldErrors });
  let blocked = $derived(Object.keys(check.errors).length > 0);
  let skippedRows = $derived(
    outcome ? new Set(outcome.problems.filter((p) => p.skipped).map((p) => p.row)).size : 0
  );

  function buildAutoMapping(headers: string[], targetKeys: string[]) {
    const m: Record<string, string> = {};
    for (const h of headers) {
      const hLower = h.toLowerCase().trim();
      const match = targetKeys.find((k) => k.toLowerCase() === hLower);
      m[h] = match ?? '';
    }
    return m;
  }

  function reset() {
    csvHeaders = [];
    preview = [];
    rows = [];
    mapping = {};
    newFields = {};
    fieldErrors = {};
    attempted = false;
    error = null;
  }

  function clearFieldError(header: string) {
    if (!(header in fieldErrors)) return;
    const updated = { ...fieldErrors };
    delete updated[header];
    fieldErrors = updated;
  }

  function onMappingChange(header: string, value: string) {
    mapping = { ...mapping, [header]: value };
    clearFieldError(header);
    if (value === NEW_FIELD && !newFields[header]) {
      newFields = { ...newFields, [header]: { label: header, type: 'text' } };
    } else if (value !== NEW_FIELD) {
      const updated = { ...newFields };
      delete updated[header];
      newFields = updated;
    }
  }

  function message(cause: unknown) {
    return cause instanceof ApiError ? cause.message : 'Could not reach the server. Try again.';
  }

  async function readFile(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    error = null;
    uploading = true;
    try {
      const data = parseCSVWithHeaders(await file.text());
      if (data.length === 0) {
        error = `${file.name} is empty or has no data rows below the header row.`;
      } else if (data.length > MAX_ROWS) {
        error = `${file.name} has ${data.length} rows. Import at most ${MAX_ROWS} at a time.`;
      } else {
        csvHeaders = Object.keys(data[0]);
        preview = data.slice(0, 5);
        rows = data;
        mapping = buildAutoMapping(
          csvHeaders,
          targetFields.map((f) => f.key)
        );
      }
    } catch {
      error = `Could not read ${file.name}. Check that it is a CSV file saved as UTF-8 text.`;
    } finally {
      uploading = false;
    }
  }

  /** Adds the fields the owner asked for; returns the final column-to-field mapping, or null
   * when a field could not be added (the error is shown at its column). */
  async function resolveNewFields(): Promise<Record<string, string> | null> {
    const resolved = { ...mapping };
    const known = new Set(targetFields.map((f) => f.key));
    let added = false;
    let failed = false;
    for (const [header, def] of Object.entries(newFields)) {
      if (resolved[header] !== NEW_FIELD) continue;
      const label = def.label.trim();
      const key = slugify(label);
      if (!known.has(key)) {
        try {
          await api(`/api/projects/${projectId}/fields`, {
            method: 'POST',
            body: { entityType: page.data?.entityType, key, label, fieldType: def.type }
          });
        } catch (cause) {
          // 409: the field already exists (added since this page loaded); use it.
          if (!(cause instanceof ApiError && cause.status === 409)) {
            fieldErrors = {
              ...fieldErrors,
              [header]: `Could not add the field "${label}": ${message(cause)}`
            };
            failed = true;
            break;
          }
        }
        known.add(key);
        added = true;
      }
      resolved[header] = key;
    }
    // Refresh targetFields so a second import does not try to add the same fields again.
    if (added) await invalidateAll();
    return failed ? null : resolved;
  }

  async function runImport(event: SubmitEvent) {
    event.preventDefault();
    attempted = true;
    error = null;
    if (blocked) return;
    uploading = true;
    try {
      const resolved = await resolveNewFields();
      if (!resolved) {
        error = 'Nothing was imported. Fix the highlighted columns, then try again.';
        return;
      }
      const types = new Map(targetFields.map((f) => [f.key, f.type]));
      const labels = new Map(targetFields.map((f) => [f.key, f.label]));
      for (const [header, def] of Object.entries(newFields)) {
        const key = resolved[header];
        if (!key) continue;
        if (!types.has(key)) types.set(key, def.type as TargetField['type']);
        if (!labels.has(key)) labels.set(key, def.label.trim());
      }
      const converted = rows.map((row, index) => toRow(row, index + 2, resolved, types, labels));
      const apiRows = converted.map((c) => c.row);
      const warnings = converted.flatMap((c) => c.problems);
      try {
        const result = await importCsvRows(projectId, route, apiRows);
        const problems = [...serverProblems(result.errors, resolved), ...warnings].sort(
          (a, b) => a.row - b.row
        );
        outcome = { created: result.created, updated: result.updated, problems, rejected: false };
      } catch (cause) {
        if (!(cause instanceof ApiError && cause.issues.length)) throw cause;
        outcome = {
          created: 0,
          updated: 0,
          problems: rejectedProblems(cause.issues, apiRows, resolved, labels),
          rejected: true
        };
      }
    } catch (cause) {
      error =
        cause instanceof ApiError && cause.status < 500
          ? `Nothing was imported. ${message(cause)}`
          : `${message(cause)} The import may have partly finished, so check the list before importing again.`;
    } finally {
      uploading = false;
    }
  }
</script>

<svelte:head>
  <title
    >Import CSV — {page.data?.entityType
      ? ENTITY_PLURAL[page.data.entityType as EntityType]
      : 'Entities'} — {page.data?.projectName || 'Project'} — DreamForge</title
  >
</svelte:head>

<div class="mx-auto max-w-4xl p-6">
  <div class="mb-6">
    <a
      href="/projects/{projectId}/{route}"
      class="mb-4 flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft class="h-4 w-4" />
      Back to {page.data?.entityType
        ? ENTITY_PLURAL[page.data.entityType as EntityType]
        : 'Entities'}
    </a>
    <h1 class="text-2xl font-bold">Import CSV</h1>
    <p class="text-sm text-muted-foreground">
      Upload a CSV file to create or update {page.data?.entityType
        ? ENTITY_PLURAL[page.data.entityType as EntityType].toLowerCase()
        : 'entities'}. Rows are matched by ID first, then by name.
      <a class="underline" href={csvUrl(projectId, route)} download
        >Download the current {page.data?.entityType
          ? ENTITY_PLURAL[page.data.entityType as EntityType].toLowerCase()
          : 'entities'} as CSV</a
      > to use as a template.
    </p>
  </div>

  {#if error}<p role="alert" class="mb-4 text-sm text-destructive">{error}</p>{/if}

  {#if outcome}
    <div class="mb-6 rounded-lg border border-border bg-card p-6">
      <h2 class="mb-2 text-lg font-semibold">
        {#if outcome.rejected}
          Nothing was imported
        {:else if outcome.problems.length}
          Import finished with problems
        {:else}
          Import complete
        {/if}
      </h2>
      {#if outcome.rejected}
        <p class="text-sm text-muted-foreground">
          The file has values the server can't take. Fix these rows in the CSV, then import it
          again.
        </p>
      {:else}
        <p class="text-sm text-muted-foreground">
          Created: {outcome.created} &middot; Updated: {outcome.updated}{skippedRows
            ? ` · Skipped: ${skippedRows} ${skippedRows === 1 ? 'row' : 'rows'}`
            : ''}
        </p>
      {/if}
      {#if outcome.problems.length > 0}
        <div class="mt-4 max-h-96 overflow-auto rounded border border-border">
          <table class="w-full text-xs">
            <thead class="sticky top-0 bg-card">
              <tr class="border-b border-border text-left text-muted-foreground">
                <th class="px-2 py-1 font-medium">Row</th>
                <th class="px-2 py-1 font-medium">Name</th>
                <th class="px-2 py-1 font-medium">Column</th>
                <th class="px-2 py-1 font-medium">Problem</th>
              </tr>
            </thead>
            <tbody>
              {#each outcome.problems.slice(0, SHOWN_PROBLEMS) as problem, index (index)}
                <tr class="border-b border-border/50 align-top">
                  <td class="px-2 py-1 tabular-nums">{problem.row || ''}</td>
                  <td class="px-2 py-1">{problem.name}</td>
                  <td class="px-2 py-1 font-mono">{problem.columns.join(', ')}</td>
                  <td class="px-2 py-1 {problem.skipped ? 'text-destructive' : ''}">
                    {problem.skipped && !outcome.rejected ? 'Row skipped. ' : ''}{problem.message}
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
        {#if outcome.problems.length > SHOWN_PROBLEMS}
          <p class="mt-2 text-xs text-muted-foreground">
            Showing the first {SHOWN_PROBLEMS} of {outcome.problems.length} problems.
          </p>
        {/if}
      {/if}
      <div class="mt-4 flex gap-2">
        {#if outcome.rejected}
          <Button onclick={() => (outcome = null)}>Back to Mapping</Button>
        {/if}
        <Button
          variant={outcome.rejected ? 'outline' : 'default'}
          onclick={() => {
            outcome = null;
            reset();
          }}
        >
          Import Another File
        </Button>
        <Button variant="outline" onclick={() => goto(`/projects/${projectId}/${route}`)}>
          Back to List
        </Button>
      </div>
    </div>
  {:else if csvHeaders.length > 0}
    <div class="mb-6 rounded-lg border border-border bg-card p-4">
      <h2 class="mb-4 text-lg font-semibold">Map Columns</h2>
      <p class="mb-4 text-xs text-muted-foreground">
        Map CSV columns to entity fields.{canAddFields
          ? ' Choose "New field..." to create a new field from a column.'
          : ''} Leave blank to skip.
      </p>

      <form onsubmit={runImport} class="space-y-3">
        <div class="overflow-x-auto">
          <table class="w-full text-sm">
            <thead>
              <tr class="border-b border-border">
                <th class="px-2 py-1 text-left text-xs text-muted-foreground font-medium"
                  >CSV Column</th
                >
                <th class="px-2 py-1 text-left text-xs text-muted-foreground font-medium"
                  >Map to Field</th
                >
                <th class="px-2 py-1 text-left text-xs text-muted-foreground font-medium"
                  >Preview</th
                >
              </tr>
            </thead>
            <tbody>
              {#each csvHeaders as header, index (header)}
                {@const problem = columnErrors[header]}
                {@const note = check.notes[header]}
                <tr class="border-b border-border/50 {problem ? 'bg-destructive/5' : ''}">
                  <td class="px-2 py-1.5 font-mono text-xs align-top pt-3">{header}</td>
                  <td class="px-2 py-1.5 align-top">
                    <Select
                      type="single"
                      value={mapping[header] || ''}
                      onValueChange={(v) => onMappingChange(header, v)}
                    >
                      <SelectTrigger
                        class="w-full text-xs {problem ? 'border-destructive' : ''}"
                        aria-label="Map column {header} to"
                        aria-invalid={problem ? 'true' : undefined}
                        aria-describedby={problem || note ? `column-${index}-help` : undefined}
                      >
                        <SelectValue placeholder="Skip" />
                      </SelectTrigger>
                      <SelectContent class="text-xs">
                        <SelectItem value="" label="Skip">— Skip —</SelectItem>
                        {#if canAddFields}
                          <SelectItem value={NEW_FIELD} label="New field"
                            >— New field... —</SelectItem
                          >
                        {/if}
                        {#each targetFields as field}
                          <SelectItem value={field.key} label={field.label}
                            >{field.label}</SelectItem
                          >
                        {/each}
                      </SelectContent>
                    </Select>
                    {#if mapping[header] === NEW_FIELD}
                      <div class="mt-1.5 space-y-1">
                        <input
                          type="text"
                          class="w-full rounded border bg-background px-2 py-1 text-xs {problem
                            ? 'border-destructive'
                            : 'border-input'}"
                          placeholder="Field label"
                          aria-label="Label for the new field from column {header}"
                          aria-invalid={problem ? 'true' : undefined}
                          aria-describedby={problem || note ? `column-${index}-help` : undefined}
                          value={newFields[header]?.label ?? header}
                          oninput={(e) => {
                            clearFieldError(header);
                            newFields = {
                              ...newFields,
                              [header]: {
                                ...newFields[header],
                                label: (e.target as HTMLInputElement).value
                              }
                            };
                          }}
                        />
                        <Select
                          type="single"
                          value={newFields[header]?.type ?? 'text'}
                          onValueChange={(v) => {
                            newFields = {
                              ...newFields,
                              [header]: {
                                ...newFields[header],
                                type: v
                              }
                            };
                          }}
                        >
                          <SelectTrigger class="w-full text-xs">
                            <SelectValue placeholder="Text" />
                          </SelectTrigger>
                          <SelectContent class="text-xs">
                            {#each FIELD_TYPE_OPTIONS as opt}
                              <SelectItem value={opt.value} label={opt.label}
                                >{opt.label}</SelectItem
                              >
                            {/each}
                          </SelectContent>
                        </Select>
                      </div>
                    {/if}
                    {#if problem}
                      <p id="column-{index}-help" class="mt-1 text-xs text-destructive">
                        {problem}
                      </p>
                    {:else if note}
                      <p id="column-{index}-help" class="mt-1 text-xs text-muted-foreground">
                        {note}
                      </p>
                    {/if}
                  </td>
                  <td
                    class="px-2 py-1.5 text-xs text-muted-foreground align-top pt-3 max-w-[200px]"
                  >
                    <div class="space-y-0.5">
                      {#each preview.slice(0, 3) as row}
                        <div class="truncate">{row[header] || ''}</div>
                      {/each}
                    </div>
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>

        <p class="text-xs text-muted-foreground">
          Showing {preview.length} preview rows of {rows.length} total.
        </p>

        {#if check.errors['']}
          <p class="text-sm text-destructive">{check.errors['']}</p>
        {/if}
        {#if attempted && blocked}
          <p role="alert" class="text-sm text-destructive">
            Nothing was imported. Fix the {Object.keys(check.errors).filter(Boolean).length
              ? 'highlighted columns'
              : 'mapping'} first.
          </p>
        {/if}

        <div class="flex gap-2">
          <Button type="submit" disabled={uploading}>
            {uploading ? 'Importing...' : 'Import Data'}
          </Button>
          <Button type="button" variant="outline" onclick={reset}>Cancel</Button>
        </div>
      </form>
    </div>

    <div class="rounded-lg border border-border bg-card p-4">
      <h3 class="mb-2 text-sm font-medium">Data Preview</h3>
      <div class="overflow-x-auto">
        <table class="w-full text-xs">
          <thead>
            <tr class="border-b border-border">
              {#each csvHeaders as header}
                <th class="px-2 py-1 text-left text-muted-foreground font-medium">{header}</th>
              {/each}
            </tr>
          </thead>
          <tbody>
            {#each preview as row}
              <tr class="border-b border-border/50">
                {#each csvHeaders as header}
                  <td class="px-2 py-1 max-w-[150px] truncate">{row[header] || ''}</td>
                {/each}
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    </div>
  {:else}
    <div class="rounded-lg border border-border bg-card p-6">
      <div class="space-y-4">
        {#if uploading}
          <div
            class="flex flex-col items-center justify-center rounded-lg border-2 border-dashed border-border p-8 gap-2"
          >
            <div
              class="h-6 w-6 animate-spin rounded-full border-2 border-primary border-t-transparent"
            ></div>
            <span class="text-sm text-muted-foreground">Reading...</span>
          </div>
        {:else}
          <label
            class="flex cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed border-border p-8 hover:border-primary/50 transition-colors"
          >
            <Upload class="h-8 w-8 text-muted-foreground" />
            <span class="text-sm text-muted-foreground">Click to upload a CSV file</span>
            <span class="text-xs text-muted-foreground/60">.csv files only</span>
            <input type="file" name="file" accept=".csv" class="hidden" onchange={readFile} />
          </label>
        {/if}
      </div>
    </div>
  {/if}
</div>
