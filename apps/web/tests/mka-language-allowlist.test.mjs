import { describe, expect, test } from 'bun:test'

const {
  parseLanguageAllowlist,
  filterAllowedLanguages,
  isLanguageAllowed,
  allowedLanguageOrEnglish,
  i18nAllowlistOptions,
  resetDisallowedSavedLanguage,
} = await import('../lib/mka-language-allowlist.ts')
const { ALL_LANGUAGES, AVAILABLE_LANGUAGES } =
  await import('../lib/languages.ts')
const { languageOptions, UI_LOCALES } =
  await import('../components/Dashboard/Pages/Course/EditCourseLanguages/courseLanguagesModel.ts')
import { readFileSync } from 'node:fs'

const codes = (l) => l.map((x) => x.code)
const opts = (extra = {}) =>
  languageOptions({
    query: '',
    exclude: [],
    displayLocale: 'en',
    nameOf: (c) => c,
    normalize: (v) => v,
    ...extra,
  })

describe('MKA_LANGUAGES allowlist (UI list)', () => {
  test('unset / empty / blank returns every language', () => {
    for (const raw of [undefined, null, '', '  ,; ']) {
      expect(codes(filterAllowedLanguages(ALL_LANGUAGES, raw))).toEqual(
        codes(ALL_LANGUAGES)
      )
    }
    expect(parseLanguageAllowlist('')).toBeNull()
  })

  test('en,ar,es,bn gives those 4 in upstream order', () => {
    expect(codes(filterAllowedLanguages(ALL_LANGUAGES, 'bn,es,ar,en'))).toEqual(
      ['en', 'es', 'ar', 'bn']
    )
  })

  test('unknown codes are ignored', () => {
    expect(codes(filterAllowedLanguages(ALL_LANGUAGES, 'en,xx,ar'))).toEqual([
      'en',
      'ar',
    ])
  })

  test('en,ur,ar,es,bn gives those 5 in upstream order', () => {
    expect(
      codes(filterAllowedLanguages(ALL_LANGUAGES, 'bn,ur,es,ar,en'))
    ).toEqual(['en', 'es', 'ar', 'bn', 'ur'])
  })

  test('ur is a shipped UI language and RTL', () => {
    const ur = ALL_LANGUAGES.find((l) => l.code === 'ur')
    expect(ur).toBeDefined()
    expect(ur.dir).toBe('rtl')
    expect(ur.nativeName).toBe('اردو')
    expect(ur.translationKey).toBe('common.urdu')
  })

  test('English is always kept, case and whitespace tolerated', () => {
    expect(codes(filterAllowedLanguages(ALL_LANGUAGES, ' AR , es '))).toEqual([
      'en',
      'es',
      'ar',
    ])
  })

  test('with no allowlist the filter is the full list; captions keep ALL_LANGUAGES', () => {
    // Explicit raw value: never depends on the real MKA_LANGUAGES config.
    expect(codes(filterAllowedLanguages(ALL_LANGUAGES, ''))).toEqual(
      codes(ALL_LANGUAGES)
    )
    expect(AVAILABLE_LANGUAGES.every((l) => ALL_LANGUAGES.includes(l))).toBe(
      true
    )
    expect(ALL_LANGUAGES.length).toBe(23)
    const captions = readFileSync(
      new URL(
        '../components/Objects/Activities/Video/CaptionsSettings.tsx',
        import.meta.url
      ),
      'utf8'
    )
    expect(captions).toMatch(
      /import \{ ALL_LANGUAGES as AVAILABLE_LANGUAGES \} from '@\/lib\/languages'/
    )
  })
})

describe('saved-language fallback', () => {
  const allowed = parseLanguageAllowlist('en,ar,es,bn')
  test('allowed languages and regional variants pass; others fall back to en', () => {
    expect(isLanguageAllowed('ar', allowed)).toBe(true)
    expect(isLanguageAllowed('es-MX', allowed)).toBe(true)
    expect(allowedLanguageOrEnglish('fr', allowed)).toBe('en')
    expect(allowedLanguageOrEnglish('fa', allowed)).toBe('en')
    expect(allowedLanguageOrEnglish('fr', null)).toBe('fr')
  })
  test('saved disallowed language + allowed browser language resolves to en', () => {
    const mem = { local: 'fr', cookie: 'fr' }
    const store = {
      getLocal: () => mem.local,
      setLocal: (v) => (mem.local = v),
      getCookie: () => mem.cookie,
      setCookie: (v) => (mem.cookie = v),
    }
    expect(resetDisallowedSavedLanguage(allowed, store)).toBe(true)
    // detector now finds saved 'en' first, before a browser 'ar'
    expect(mem).toEqual({ local: 'en', cookie: 'en' })
  })
  test('allowed or empty saved language is left alone; no allowlist is a no-op', () => {
    const mem = { local: 'ar', cookie: null }
    const store = {
      getLocal: () => mem.local,
      setLocal: (v) => (mem.local = v),
      getCookie: () => mem.cookie,
      setCookie: (v) => (mem.cookie = v),
    }
    expect(resetDisallowedSavedLanguage(allowed, store)).toBe(false)
    mem.local = 'fr'
    expect(resetDisallowedSavedLanguage(null, store)).toBe(false)
    expect(mem.local).toBe('fr')
  })
  test('i18next only gets supportedLngs when an allowlist is set', () => {
    expect(i18nAllowlistOptions(null)).toEqual({})
    expect(i18nAllowlistOptions(allowed).supportedLngs).toContain('ar')
    expect(i18nAllowlistOptions(allowed).supportedLngs).not.toContain('fr')
  })
})

describe('course translation picker', () => {
  test('no allowlist = upstream list', () => {
    expect(codes(opts())).toEqual([...UI_LOCALES])
  })
  test('allowlist limits the options; ur is offered although it is not a UI locale', () => {
    const got = codes(
      opts({ allowed: parseLanguageAllowlist('en,ur,ar,es,bn,xx') })
    )
    expect(got.sort()).toEqual(['ar', 'bn', 'en', 'es', 'ur'])
  })
  test('search and typed codes respect the allowlist', () => {
    const allowed = parseLanguageAllowlist('en,ar,ur')
    expect(codes(opts({ query: 'f', allowed }))).toEqual([])
    expect(codes(opts({ query: 'ur', allowed }))).toEqual(['ur'])
    expect(codes(opts({ query: 'ar-EG', allowed }))).toEqual(['ar-EG'])
    expect(codes(opts({ query: 'fr-CA', allowed }))).toEqual([])
  })
})
