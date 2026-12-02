/**
 * Parsing for the standard MeshCore "add contact" link, as encoded in the
 * contact QR codes shown by the official MeshCore apps:
 *
 *   meshcore://contact/add?name=Example+Contact&public_key=<64 hex>&type=1
 *
 * See https://docs.meshcore.io/qr_codes/
 */

export interface MeshcoreContactLink {
  name: string;
  publicKey: string;
  type: number;
}

export type MeshcoreContactLinkResult =
  { ok: true; contact: MeshcoreContactLink } | { ok: false; error: string };

/** Contact types RemoteTerm can create (1=client, 2=repeater, 3=room server). */
const SUPPORTED_TYPES = new Set([1, 2, 3]);

export function parseMeshcoreContactLink(raw: string): MeshcoreContactLinkResult {
  const text = raw.trim();
  const match = /^meshcore:\/\/contact\/add\/?\?(.*)$/i.exec(text);
  if (!match) {
    return { ok: false, error: 'Not a meshcore://contact/add link' };
  }

  // URLSearchParams decodes both '+' and %xx escapes, as in the app's links.
  const params = new URLSearchParams(match[1]);

  const publicKey = (params.get('public_key') ?? '').trim().toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(publicKey)) {
    return { ok: false, error: 'Link has no valid 64-character public key' };
  }

  const name = (params.get('name') ?? '').trim();

  const typeParam = params.get('type');
  let type = 1;
  if (typeParam !== null && typeParam.trim() !== '') {
    type = Number(typeParam);
    if (!SUPPORTED_TYPES.has(type)) {
      return { ok: false, error: `Contact type ${typeParam} is not supported by RemoteTerm` };
    }
  }

  return { ok: true, contact: { name, publicKey, type } };
}
