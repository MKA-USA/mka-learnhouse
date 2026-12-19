import { describe, expect, test } from 'bun:test'

const {
  parseLanguageAllowlist,
  filterAllowedLanguages,
  isLanguageAllowed,
  allowedLanguageOrEnglish,
  i18nAllowlistOptions,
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

  test('unknown codes are ignored (ur has no UI language yet)', () => {
    expect(codes(filterAllowedLanguages(ALL_LANGUAGES, 'en,ur,xx,ar'))).toEqual(
      ['en', 'ar']
    )
  })

  test('English is always kept, case and whitespace tolerated', () => {
    expect(codes(filterAllowedLanguages(ALL_LANGUAGES, ' AR , es '))).toEqual([
      'en',
      'es',
      'ar',
    ])
  })

  test('with no env set AVAILABLE_LANGUAGES is the full list; captions keep ALL_LANGUAGES', () => {
    expect(codes(AVAILABLE_LANGUAGES)).toEqual(codes(ALL_LANGUAGES))
    expect(ALL_LANGUAGES.length).toBe(22)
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
