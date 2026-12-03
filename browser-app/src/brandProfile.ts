import { apiJson } from './api';

export type LikedBrand = {
  name: string;
  handle?: string;
  url: string;
  platform: string;
  followers?: number;
  why_relevant?: string;
  thumbnails?: string[];
};

export type BrandProfile = {
  identity: string;
  audience: string;
  differentiator: string;
  tone: string;
  keywords: string[];
  liked_brands?: LikedBrand[];
};

export const BRAND_PROFILE_KEY = 'aibrand_brand_profile';
export const BRAND_UPDATED_EVENT = 'aibrand-brand-updated';

const EMPTY_BRAND: BrandProfile = {
  identity: '',
  audience: '',
  differentiator: '',
  tone: '',
  keywords: [],
  liked_brands: [],
};

export function normalizeLikedBrands(items: unknown): LikedBrand[] {
  if (!Array.isArray(items)) return [];
  const seen = new Set<string>();
  const out: LikedBrand[] = [];
  for (const raw of items) {
    if (!raw || typeof raw !== 'object') continue;
    const item = raw as Partial<LikedBrand>;
    const url = String(item.url || '')
      .trim()
      .slice(0, 500);
    const handle = String(item.handle || '')
      .trim()
      .slice(0, 120);
    const name = String(item.name || handle)
      .trim()
      .slice(0, 120);
    const platform = String(item.platform || 'web')
      .trim()
      .slice(0, 40);
    if (!name && !url) continue;
    const key = (url || `${platform}:${handle || name}`).toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    const thumbnails = Array.isArray(item.thumbnails)
      ? item.thumbnails
          .map((t) => String(t || '').trim())
          .filter((t) => /^(https?:\/\/|data:image\/)/i.test(t))
          .slice(0, 3)
      : [];
    const entry: LikedBrand = {
      name: name || url,
      handle,
      url,
      platform,
    };
    if (typeof item.followers === 'number' && item.followers > 0) {
      entry.followers = item.followers;
    }
    const why = String(item.why_relevant || '')
      .trim()
      .slice(0, 300);
    if (why) entry.why_relevant = why;
    if (thumbnails.length > 0) entry.thumbnails = thumbnails;
    out.push(entry);
    if (out.length >= 100) break;
  }
  return out;
}

export function normalizeKeywords(items: unknown): string[] {
  const raw = Array.isArray(items) ? items : typeof items === 'string' ? items.split(',') : [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of raw) {
    const cleaned = String(item || '')
      .trim()
      .slice(0, 80);
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
    if (out.length >= 20) break;
  }
  return out;
}

export function normalizeBrand(raw?: Partial<BrandProfile> | null): BrandProfile {
  return {
    identity: String(raw?.identity || ''),
    audience: String(raw?.audience || ''),
    differentiator: String(raw?.differentiator || ''),
    tone: String(raw?.tone || ''),
    keywords: normalizeKeywords(raw?.keywords),
    liked_brands: normalizeLikedBrands(raw?.liked_brands),
  };
}

export function loadCachedBrand(): BrandProfile {
  try {
    const raw = localStorage.getItem(BRAND_PROFILE_KEY);
    if (raw) {
      return normalizeBrand(JSON.parse(raw));
    }
  } catch {
    // ignore storage errors
  }
  return { ...EMPTY_BRAND };
}

export function hasBrandProfile(b: BrandProfile): boolean {
  return Boolean(
    b.identity.trim() ||
    b.audience.trim() ||
    b.differentiator.trim() ||
    b.tone.trim() ||
    b.keywords.length > 0 ||
    (b.liked_brands?.length ?? 0) > 0,
  );
}

export function cacheBrandProfile(raw?: Partial<BrandProfile> | null): BrandProfile {
  const next = normalizeBrand(raw);
  try {
    localStorage.setItem(BRAND_PROFILE_KEY, JSON.stringify(next));
  } catch {
    // ignore storage errors
  }
  window.dispatchEvent(new CustomEvent<BrandProfile>(BRAND_UPDATED_EVENT, { detail: next }));
  return next;
}

export async function saveBrandProfile(patch: Partial<BrandProfile>): Promise<BrandProfile> {
  const current = loadCachedBrand();
  const nextKeywords = patch.keywords !== undefined ? normalizeKeywords(patch.keywords) : current.keywords;
  const nextLikedBrands =
    patch.liked_brands !== undefined
      ? normalizeLikedBrands(patch.liked_brands)
      : normalizeLikedBrands(current.liked_brands);

  const next: BrandProfile = {
    identity: patch.identity !== undefined ? patch.identity : current.identity,
    audience: patch.audience !== undefined ? patch.audience : current.audience,
    differentiator: patch.differentiator !== undefined ? patch.differentiator : current.differentiator,
    tone: patch.tone !== undefined ? patch.tone : current.tone,
    keywords: nextKeywords,
    liked_brands: nextLikedBrands,
  };

  try {
    localStorage.setItem(BRAND_PROFILE_KEY, JSON.stringify(next));
  } catch {
    // ignore storage errors
  }

  await apiJson('/api/user/profile', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ brand: next }),
  });

  window.dispatchEvent(new CustomEvent<BrandProfile>(BRAND_UPDATED_EVENT, { detail: next }));
  return next;
}
