import { FormEvent, useState } from 'react'
import { api, errorText } from '../api'
import { ErrorNote } from '../ui'

type Step = { kind: 'password' } | { kind: 'verify' } | { kind: 'enroll'; secret: string; uri: string }

export default function Login({ onDone, notice }: { onDone: () => void; notice: string }) {
  const [step, setStep] = useState<Step>({ kind: 'password' })
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError('')
    try {
      if (step.kind === 'password') {
        const resp = await api.post('/api/auth/login', { email, password })
        setPassword('')
        setStep(resp.mfa === 'enroll' ? { kind: 'enroll', secret: resp.secret, uri: resp.otpauth_uri } : { kind: 'verify' })
      } else {
        await api.post('/api/auth/mfa', { code: code.trim() })
        onDone()
      }
    } catch (err) {
      setError(errorText(err)); setCode('')
    } finally { setBusy(false) }
  }

  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <form onSubmit={submit} className="card w-full max-w-sm p-6" autoComplete="off">
        <h1 className="text-lg font-semibold text-brand-600">Insurance Verification</h1>
        <p className="mb-4 text-sm text-slate-500">Leesburg Bright Dental</p>
        {notice && <p className="mb-3 rounded-md bg-slate-100 px-3 py-2 text-sm text-slate-700">{notice}</p>}
        <ErrorNote text={error} />
        {step.kind === 'password' ? (
          <>
            <label className="mb-3 block text-sm font-medium">Email
              <input className="input mt-1 w-full" type="email" name="email" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} />
            </label>
            <label className="mb-4 block text-sm font-medium">Password
              <input className="input mt-1 w-full" type="password" name="password" required value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
          </>
        ) : (
          <>
            {step.kind === 'enroll' && (
              <div className="mb-4 text-sm text-slate-700">
                <p className="mb-2 font-medium">Set up two-step sign-in</p>
                <p className="mb-2">Add this key to an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password), then enter the 6-digit code it shows.</p>
                <code data-testid="totp-secret" className="block break-all rounded bg-slate-100 px-2 py-1.5 font-mono text-xs">{step.secret}</code>
              </div>
            )}
            <label className="mb-4 block text-sm font-medium">6-digit code from your authenticator app
              <input className="input mt-1 w-full font-mono tracking-widest" name="code" inputMode="numeric" pattern="[0-9]{6}" maxLength={6}
                required autoFocus value={code} onChange={(e) => setCode(e.target.value)} />
            </label>
          </>
        )}
        <button className="btn-primary w-full" disabled={busy}>{step.kind === 'password' ? 'Continue' : 'Sign in'}</button>
      </form>
    </div>
  )
}
