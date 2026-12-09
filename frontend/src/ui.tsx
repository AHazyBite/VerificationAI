import { ReactNode, useCallback, useEffect, useState } from 'react'
import { errorText, STATUS_LABEL } from './api'

export function useLoad<T>(loader: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const reload = useCallback(() => {
    setError('')
    return loader().then(setData).catch((e) => setError(errorText(e)))
  }, deps)
  useEffect(() => { reload() }, [reload])
  return { data, error, reload, setData }
}

export function Page({ title, actions, children, sub }: { title: string; sub?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <div className="mx-auto max-w-7xl px-6 py-6">
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">{title}</h1>
          {sub && <p className="mt-0.5 text-sm text-slate-500">{sub}</p>}
        </div>
        <div className="no-print flex flex-wrap items-center gap-2">{actions}</div>
      </div>
      {children}
    </div>
  )
}

export function Loading({ error }: { error?: string }) {
  return error ? <ErrorNote text={error} /> : <p className="p-6 text-sm text-slate-500">Loading…</p>
}
export function ErrorNote({ text }: { text: string }) {
  return text ? <p role="alert" className="mb-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">{text}</p> : null
}
export function Empty({ children }: { children: ReactNode }) {
  return <p className="px-3 py-6 text-center text-sm text-slate-500">{children}</p>
}

const SEVERITY: Record<string, string> = {
  block: 'bg-red-100 text-red-800 border-red-200', warn: 'bg-amber-100 text-amber-900 border-amber-200',
  info: 'bg-sky-50 text-sky-800 border-sky-200',
}
const SEVERITY_WORD: Record<string, string> = { block: 'Block', warn: 'Warning', info: 'Info' }
export function Severity({ level }: { level: string }) {
  return <span className={`inline-block rounded border px-1.5 py-0.5 text-xs font-semibold ${SEVERITY[level] ?? ''}`}>{SEVERITY_WORD[level] ?? level}</span>
}
export function StatusPill({ status }: { status: string | null }) {
  const color = status === 'approved' || status === 'ready_to_approve' ? 'bg-emerald-100 text-emerald-800'
    : status === 'needs_review' ? 'bg-amber-100 text-amber-900' : status === 'error' ? 'bg-red-100 text-red-800' : 'bg-slate-100 text-slate-700'
  return <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${color}`}>{status ? STATUS_LABEL[status] ?? status : 'Not verified'}</span>
}
