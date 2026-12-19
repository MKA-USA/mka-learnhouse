// MKA fork: limit the language dropdowns to an allowlist set by env var.
//
//   MKA_LANGUAGES=en,ur,ar,es,bn
//
// Unset or empty = upstream behaviour (every language). Unknown codes are
// ignored, English is always kept. The value reaches the browser at container
// start through server-wrapper.js (runtime-config.js), so changing it needs a
// redeploy/restart of the web container but no image rebuild.
//
// Pure helpers first (unit tested in tests/mka-language-allowlist.test.mjs);
// `getLanguageAllowlist` is the only function that reads configuration.

import { getConfig } from '@services/config/config'

const ENGLISH = 'en'

/** Lower-cased, de-duplicated codes from a comma/space/semicolon separated list; English always included. null when unset/empty. */
export function parseLanguageAllowlist(raw?: string | null): string[] | null {
  const codes = (raw ?? '')
    .split(/[\s,;]+/)
    .map((c) => c.trim().toLowerCase().replace(/_/g, '-'))
    .filter(Boolean)
  if (codes.length === 0) return null
  const out = [ENGLISH]
  for (const c of codes) if (!out.includes(c)) out.push(c)
  return out
}

/** The configured allowlist (English included), or null for "all languages". */
export function getLanguageAllowlist(): string[] | null {
  return parseLanguageAllowlist(
    getConfig('MKA_LANGUAGES') || getConfig('NEXT_PUBLIC_MKA_LANGUAGES')
  )
}

/** `all` limited to the allowlist, in `all`'s order. Unknown codes are ignored; `raw` unset/empty returns `all` unchanged. */
export function filterAllowedLanguages<T extends { code: string }>(
  all: readonly T[],
  raw: string | null | undefined = getConfig('MKA_LANGUAGES') ||
    getConfig('NEXT_PUBLIC_MKA_LANGUAGES')
): T[] {
  const allowed = parseLanguageAllowlist(raw)
  if (!allowed) return [...all]
  return all.filter((l) => allowed.includes(l.code.toLowerCase()))
}

/** Is this UI language (or a regional variant of it, e.g. en-GB) allowed? True when no allowlist is set. */
export function isLanguageAllowed(
  code: string | null | undefined,
  allowed: readonly string[] | null = getLanguageAllowlist()
): boolean {
  if (!allowed) return true
  const c = String(code ?? '')
    .toLowerCase()
    .replace(/_/g, '-')
  return allowed.includes(c) || allowed.includes(c.split('-')[0])
}

/** `code` when allowed, else English: where a saved or org-default language falls back. */
export function allowedLanguageOrEnglish(
  code: string,
  allowed: readonly string[] | null = getLanguageAllowlist()
): string {
  return isLanguageAllowed(code, allowed) ? code : ENGLISH
}

/** i18next init options that make the detector skip a saved/browser language outside the allowlist (falls back to English). Empty when no allowlist. */
export function i18nAllowlistOptions(
  allowed: readonly string[] | null = getLanguageAllowlist()
) {
  return allowed
    ? { supportedLngs: ['cimode', ...allowed], nonExplicitSupportedLngs: true }
    : {}
}
