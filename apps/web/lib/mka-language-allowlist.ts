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

/**
 * A language the visitor saved earlier (localStorage `i18nextLng`, cookie `i18next`)
 * that the allowlist now excludes is reset to English. Without this the detector
 * skips the unsupported saved value and falls through to the browser language
 * (saved `fr` + browser `ar` would start in Arabic). Returns true if it reset anything.
 * `store` is injectable for tests; it defaults to the browser's localStorage/document.
 */
export function resetDisallowedSavedLanguage(
  allowed: readonly string[] | null = getLanguageAllowlist(),
  store: {
    getLocal(): string | null
    setLocal(_v: string): void
    getCookie(): string | null
    setCookie(_v: string): void
  } | null = browserStore()
): boolean {
  if (!allowed || !store) return false
  let reset = false
  const local = store.getLocal()
  if (local && !isLanguageAllowed(local, allowed)) {
    store.setLocal(ENGLISH)
    reset = true
  }
  const cookie = store.getCookie()
  if (cookie && !isLanguageAllowed(cookie, allowed)) {
    store.setCookie(ENGLISH)
    reset = true
  }
  return reset
}

function browserStore() {
  if (typeof window === 'undefined') return null
  const safe = <T>(fn: () => T, fallback: T): T => {
    try {
      return fn()
    } catch {
      return fallback
    }
  }
  return {
    getLocal: () => safe(() => window.localStorage.getItem('i18nextLng'), null),
    setLocal: (v: string) =>
      safe(() => window.localStorage.setItem('i18nextLng', v), undefined),
    getCookie: () =>
      safe(() => {
        const m = document.cookie.match(/(?:^|;\s*)i18next=([^;]*)/)
        return m ? decodeURIComponent(m[1]) : null
      }, null),
    setCookie: (v: string) =>
      safe(() => {
        document.cookie = `i18next=${v}; path=/; SameSite=Lax`
      }, undefined),
  }
}

/** i18next init options that make the detector skip a saved/browser language outside the allowlist (falls back to English). Empty when no allowlist. Also resets a disallowed saved language to English (see resetDisallowedSavedLanguage). */
export function i18nAllowlistOptions(
  allowed: readonly string[] | null = getLanguageAllowlist()
) {
  resetDisallowedSavedLanguage(allowed)
  return allowed
    ? { supportedLngs: ['cimode', ...allowed], nonExplicitSupportedLngs: true }
    : {}
}
