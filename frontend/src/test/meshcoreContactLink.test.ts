import { describe, it, expect } from 'vitest';

import { parseMeshcoreContactLink } from '../utils/meshcoreContactLink';

const KEY = '9cd8fcf22a47333b591d96a2b848b73f457b1bb1a3ea2453a885f9e5787765b1';

describe('parseMeshcoreContactLink', () => {
  it('parses the documented example link', () => {
    expect(
      parseMeshcoreContactLink(
        `meshcore://contact/add?name=Example+Contact&public_key=${KEY}&type=1`
      )
    ).toEqual({ ok: true, contact: { name: 'Example Contact', publicKey: KEY, type: 1 } });
  });

  it('decodes %xx escapes, trims whitespace and lowercases the key', () => {
    const result = parseMeshcoreContactLink(
      `  meshcore://contact/add?name=Caf%C3%A9%20%F0%9F%93%A1&public_key=${KEY.toUpperCase()}&type=3 `
    );
    expect(result).toEqual({ ok: true, contact: { name: 'Café 📡', publicKey: KEY, type: 3 } });
  });

  it('defaults to client type when type is missing', () => {
    const result = parseMeshcoreContactLink(`meshcore://contact/add?public_key=${KEY}`);
    expect(result).toEqual({ ok: true, contact: { name: '', publicKey: KEY, type: 1 } });
  });

  it('rejects other links', () => {
    expect(parseMeshcoreContactLink('meshcore://channel/add?name=Public&secret=00').ok).toBe(false);
    expect(parseMeshcoreContactLink('https://example.com').ok).toBe(false);
  });

  it('rejects a bad key', () => {
    expect(parseMeshcoreContactLink('meshcore://contact/add?name=X&public_key=abc&type=1')).toEqual(
      { ok: false, error: 'Link has no valid 64-character public key' }
    );
  });

  it('rejects unsupported types such as sensors', () => {
    expect(
      parseMeshcoreContactLink(`meshcore://contact/add?name=S&public_key=${KEY}&type=4`)
    ).toEqual({ ok: false, error: 'Contact type 4 is not supported by RemoteTerm' });
  });
});
