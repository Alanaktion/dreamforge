import { describe, expect, it } from 'vitest';
import { api, ApiError } from '../api';

function reply(status: number, payload: unknown): typeof fetch {
  return (async () => new Response(JSON.stringify(payload), { status })) as typeof fetch;
}

async function failure(request: Promise<unknown>): Promise<ApiError> {
  try {
    await request;
  } catch (cause) {
    return cause as ApiError;
  }
  throw new Error('The request succeeded');
}

describe('api errors', () => {
  it('names the input behind a validation error', async () => {
    const detail = [{ loc: ['body', 'fieldType'], msg: 'Field required', type: 'missing' }];
    const error = await failure(api('/x', { fetch: reply(422, { detail }) }));
    expect(error).toBeInstanceOf(ApiError);
    expect(error.message).toBe('Field type: Field required');
    expect(error.issues).toEqual([{ loc: ['body', 'fieldType'], msg: 'Field required' }]);
  });

  it('keeps plain messages', async () => {
    const error = await failure(api('/x', { fetch: reply(400, { detail: 'Nope' }) }));
    expect(error.message).toBe('Nope');
    expect(error.issues).toEqual([]);
  });
});
