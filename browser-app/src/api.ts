import { auth } from './firebase';
import { getMessages } from './locales';

/**
 * Browser-based API client for backend communication.
 * In dev mode, /api requests proxy to http://127.0.0.1:8765.
 */
function browserSignatureDigits(): string {
  const nav = typeof navigator !== 'undefined' ? navigator : ({} as Partial<Navigator>);
  const scr = typeof screen !== 'undefined' ? screen : ({} as Partial<Screen>);
  let tz = '';
  try {
    tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    tz = '';
  }
  let canvasSig = '';
  if (!/jsdom/i.test(nav.userAgent || '')) {
    try {
      const c = document.createElement('canvas');
      const ctx = c.getContext?.('2d');
      if (ctx) {
        ctx.textBaseline = 'top';
        ctx.font = '14px sans-serif';
        ctx.fillText('aibrand-sig', 2, 2);
        canvasSig = c.toDataURL().slice(-64);
      }
    } catch {
      canvasSig = '';
    }
  }
  const raw = [
    nav.userAgent || '',
    nav.language || '',
    (nav.languages || []).join(','),
    nav.platform || '',
    String(nav.hardwareConcurrency || ''),
    String(nav.maxTouchPoints || ''),
    `${scr.width || 0}x${scr.height || 0}x${scr.colorDepth || 0}`,
    tz,
    canvasSig,
  ].join('|');
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ ch, 0x85ebca6b) >>> 0;
  }
  const combined = BigInt(h1) * 4294967296n + BigInt(h2);
  const num = 100000000000n + (combined % 900000000000n);
  return num.toString();
}

function clientId(): string {
  return `user-${browserSignatureDigits()}`;
}

export const TEMP_USER_ID_KEY = 'aibrand_temp_user_id';

export function getTempUserId(): string | null {
  try {
    const id = localStorage.getItem(TEMP_USER_ID_KEY);
    return id && /^user-\d{12}$/.test(id) ? id : null;
  } catch {
    return null;
  }
}

export function ensureTempUserId(): string {
  const id = `user-${browserSignatureDigits()}`;
  try {
    localStorage.setItem(TEMP_USER_ID_KEY, id);
  } catch {
    // ignore storage errors
  }
  return id;
}

export function clearTempUserId(): void {
  try {
    localStorage.removeItem(TEMP_USER_ID_KEY);
  } catch {
    // ignore storage errors
  }
}

export async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
  const headers = new Headers(init?.headers);
  headers.set('X-Client-Id', clientId());
  if (auth.currentUser) {
    try {
      const token = await auth.currentUser.getIdToken();
      headers.set('Authorization', `Bearer ${token}`);
      headers.set('X-User-Id', auth.currentUser.uid);
      if (auth.currentUser.email) {
        headers.set('X-User-Email', auth.currentUser.email);
      }
    } catch {
      // Proceed without token if refresh fails
    }
  } else {
    const tempId = getTempUserId();
    if (tempId) {
      headers.set('X-Temp-User-Id', tempId);
    }
  }
  return fetch(input, { ...init, headers });
}

export async function apiJson<T = any>(input: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(input, init);
  const text = (await res.text()).trim();
  let data: any = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      // Non-JSON response body
    }
  }
  if (!res.ok) {
    const { api: apiMsg } = getMessages();
    const message =
      data?.error ||
      (res.status === 502 || res.status === 504
        ? apiMsg.backendUnreachable
        : apiMsg.serverError(res.status, res.statusText));
    const err = new Error(message) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }
  return (data ?? {}) as T;
}
