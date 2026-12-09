// Typed-enough API client. Cookies carry the session; every unsafe request
// echoes the CSRF cookie in X-CSRF-Token.
export class ApiError extends Error {
  status: number
  detail: string
  constructor(status: number, detail: string) {
    super(detail)
    this.status = status
    this.detail = detail
  }
}

function csrf(): string {
  const match = document.cookie.match(/(?:^|; )csrf=([^;]+)/)
  return match ? decodeURIComponent(match[1]) : ''
}

let onUnauthorized: () => void = () => {}
export function setUnauthorizedHandler(fn: () => void) { onUnauthorized = fn }

async function request<T>(method: string, path: string, body?: unknown, form?: FormData): Promise<T> {
  const headers: Record<string, string> = {}
  if (method !== 'GET') headers['X-CSRF-Token'] = csrf()
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const resp = await fetch(path, {
    method, headers, credentials: 'same-origin',
    body: form ?? (body !== undefined ? JSON.stringify(body) : undefined),
  })
  if (resp.status === 204) return undefined as T
  let data: any = null
  try { data = await resp.json() } catch { /* empty body */ }
  if (!resp.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : 'request_failed'
    if (resp.status === 401 && !path.startsWith('/api/auth/')) onUnauthorized()
    throw new ApiError(resp.status, detail)
  }
  return data as T
}

export const api = {
  get: <T = any>(path: string) => request<T>('GET', path),
  post: <T = any>(path: string, body: unknown = {}) => request<T>('POST', path, body),
  put: <T = any>(path: string, body: unknown) => request<T>('PUT', path, body),
  patch: <T = any>(path: string, body: unknown) => request<T>('PATCH', path, body),
  upload: <T = any>(path: string, form: FormData) => request<T>('POST', path, undefined, form),
}

const MESSAGES: Record<string, string> = {
  invalid_credentials: 'Email or password is incorrect.',
  account_locked: 'This account is locked after too many failed attempts. Try again later or ask an admin to unlock it.',
  invalid_code: 'That code is not correct. Check your authenticator app and try again.',
  forbidden: 'Your role does not allow this.',
  csrf_failed: 'Your session expired. Sign in again.',
  run_not_editable: 'This verification is already approved and can no longer be edited.',
  invalid_value: 'That value is not valid for this field.',
  file_too_large: 'That file is too large.',
  unsupported_file_type: 'Only PDF and plain text files can be uploaded.',
  not_a_pdf: 'That file is not a PDF.',
  unreadable_pdf: 'The PDF could not be read. Paste the text instead.',
  no_coverage_on_file: 'This patient has no insurance on file in Open Dental.',
  email_in_use: 'A user with that email already exists.',
  value_out_of_range: 'That value is outside the allowed range.',
  cannot_deactivate_self: 'You cannot deactivate your own account.',
  internal_error: 'Something went wrong on the server. Nothing was changed.',
}
export function errorText(err: unknown): string {
  if (err instanceof ApiError) return MESSAGES[err.detail] ?? err.detail.replace(/_/g, ' ')
  return 'Could not reach the server.'
}

export type Me = {
  id: number; email: string; name: string; role: 'admin' | 'coordinator' | 'front_desk'
  idle_minutes: number; pms_adapter: string; od_write_enabled: boolean; eligibility_adapter: string
}
export const canEdit = (me: Me) => me.role === 'admin' || me.role === 'coordinator'

export const money = (v: number | null | undefined) =>
  v === null || v === undefined ? 'Unknown' : v.toLocaleString('en-US', { style: 'currency', currency: 'USD' })
export const shortDate = (iso: string | null | undefined) => {
  if (!iso) return ''
  const [y, m, d] = iso.slice(0, 10).split('-').map(Number)
  return new Date(y, m - 1, d).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}
export const dateTime = (iso: string | null | undefined) => {
  if (!iso) return 'No appointment'
  const d = new Date(iso)
  return d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }) + ', ' +
    d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
}
export const STATUS_LABEL: Record<string, string> = {
  needs_review: 'Needs review', ready_to_approve: 'Ready to approve', approved: 'Approved', error: 'Error',
  queued: 'In progress', running: 'In progress', superseded: 'Replaced',
}
