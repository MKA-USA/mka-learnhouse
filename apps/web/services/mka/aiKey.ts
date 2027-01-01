import { getAPIUrl } from '@services/config/config'
import { RequestBodyWithAuthHeader } from '@services/utils/ts/requests'

/**
 * The signed-in user's own AI key (router: apps/api/src/routers/mka_ai_key.py). The key is write-only: it is sent
 * on save and never comes back.
 */

export const AI_PROVIDERS = [
  { value: 'anthropic', label: 'Anthropic (Claude)' },
  { value: 'openai', label: 'OpenAI' },
  { value: 'openrouter', label: 'OpenRouter' },
  { value: 'fireworks', label: 'Fireworks' },
] as const

export type AiProvider = (typeof AI_PROVIDERS)[number]['value']

export type AiKeyStatus = {
  enabled: boolean
  has_key: boolean
  provider: AiProvider | null
  model: string | null
  last4: string | null
  last_verified_at: string | null
  last_error: string | null
  is_office_account: boolean
}

export const AI_KEY_OFFICE_COPY =
  'This is a shared office account; its key passes to the next holder.'

const url = () => `${getAPIUrl()}mka/profile/ai-key`

async function call(
  method: 'GET' | 'PUT' | 'DELETE',
  token: string,
  body: unknown = null
): Promise<AiKeyStatus> {
  const res = await fetch(url(), RequestBodyWithAuthHeader(method, body, null, token))
  if (!res.ok) {
    const data = await res.json().catch(() => null)
    throw new Error(
      typeof data?.detail === 'string' ? data.detail : 'Something went wrong. Please try again.'
    )
  }
  return res.json()
}

export const getAiKey = (token: string) => call('GET', token)

export const saveAiKey = (
  token: string,
  values: { provider: AiProvider; key: string; model: string }
) => call('PUT', token, { ...values, model: values.model.trim() || null })

export const removeAiKey = (token: string) => call('DELETE', token)
