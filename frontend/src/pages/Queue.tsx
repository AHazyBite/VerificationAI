import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, canEdit, dateTime, errorText, Me, money } from '../api'
import { Empty, ErrorNote, Loading, Page, Severity, useLoad } from '../ui'

type Summary = {
  run_id: number; status: string; patient_id: number; patient_name: string; appointment_at: string | null; codes: string[]
  payer_name: string; flags: { code: string; severity: string; message: string }[]; worst_severity: string | null
  gap_fill: { task_id: number; missing: { path: string; label: string }[] } | null
  open_preauth: { id: number; cdt_code: string; status: string }[]; patient_portion: number | null; estimate_complete: boolean
}

function reason(s: Summary): JSX.Element {
  if (s.status === 'error') return <span className="text-red-700">Verification could not run. Open to retry.</span>
  const top = s.flags.filter((f) => f.severity !== 'info').slice(0, 2)
  return (
    <div className="space-y-1">
      {top.map((f, i) => <div key={i} className="flex gap-2"><Severity level={f.severity} /><span>{f.message}</span></div>)}
      {s.gap_fill && <div className="flex gap-2"><span className="rounded border border-violet-200 bg-violet-50 px-1.5 py-0.5 text-xs font-semibold text-violet-800">Gap-fill</span>
        <span>Get from {s.payer_name}: {s.gap_fill.missing.map((m) => m.label).join('; ')}</span></div>}
      {s.flags.filter((f) => f.severity !== 'info').length > 2 && <div className="text-xs text-slate-500">+ {s.flags.filter((f) => f.severity !== 'info').length - 2} more</div>}
    </div>
  )
}

export default function Queue({ me }: { me: Me }) {
  const { data, error, reload } = useLoad(() => api.get('/api/queue'), [])
  const [selected, setSelected] = useState<Set<number>>(new Set())
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [actionError, setActionError] = useState('')
  if (!data) return <Loading error={error} />
  const exceptions: Summary[] = data.exceptions
  const ready: Summary[] = data.ready
  const overdue = data.preauth_open.filter((t: any) => t.overdue)
  const allSelected = ready.length > 0 && ready.every((r) => selected.has(r.run_id))

  async function bulkApprove() {
    setBusy(true); setActionError(''); setMessage('')
    try {
      const resp = await api.post('/api/runs/bulk-approve', { run_ids: [...selected] })
      setMessage(`Approved ${resp.approved.length}.` + (resp.skipped.length ? ` ${resp.skipped.length} could not be approved and stay in the list.` : ''))
      setSelected(new Set())
      await reload()
    } catch (e) { setActionError(errorText(e)) } finally { setBusy(false) }
  }
  const toggle = (id: number) => setSelected((prev) => { const next = new Set(prev); next.has(id) ? next.delete(id) : next.add(id); return next })

  return (
    <Page title="Exceptions" sub={`${exceptions.length} need a person · ${ready.length} ready to approve` + (data.in_progress ? ` · ${data.in_progress} in progress` : '')}>
      <ErrorNote text={actionError} />
      {message && <p role="status" className="mb-3 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{message}</p>}
      {overdue.length > 0 && (
        <p className="mb-3 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
          {overdue.length} pre-authorization{overdue.length > 1 ? 's have' : ' has'} been open more than {data.preauth_reminder_days} days. <Link className="font-medium underline" to="/preauth">Open the tracker</Link>
        </p>
      )}
      <section className="card mb-6 overflow-x-auto">
        <h2 className="border-b border-slate-200 px-3 py-2 text-sm font-semibold">Needs review</h2>
        {exceptions.length === 0 ? <Empty>No exceptions. Everything verified is clean.</Empty> : (
          <table className="w-full">
            <thead><tr><th className="th">Appointment</th><th className="th">Patient</th><th className="th">Payer</th><th className="th">Why it needs you</th><th className="th text-right">Patient portion</th></tr></thead>
            <tbody>
              {exceptions.map((s) => (
                <tr key={s.run_id} className="border-t border-slate-100 hover:bg-slate-50">
                  <td className="td whitespace-nowrap">{dateTime(s.appointment_at)}<div className="text-xs text-slate-500">{s.codes.join(' ')}</div></td>
                  <td className="td"><Link className="font-medium text-brand-600 hover:underline" to={`/runs/${s.run_id}`}>{s.patient_name}</Link></td>
                  <td className="td">{s.payer_name}</td>
                  <td className="td">{reason(s)}</td>
                  <td className="td whitespace-nowrap text-right">{money(s.patient_portion)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <section className="card overflow-x-auto">
        <div className="flex items-center justify-between border-b border-slate-200 px-3 py-2">
          <h2 className="text-sm font-semibold">Ready to approve</h2>
          {canEdit(me) && <button className="btn-primary" disabled={busy || selected.size === 0} onClick={bulkApprove}>{busy ? 'Approving…' : `Approve selected (${selected.size})`}</button>}
        </div>
        {ready.length === 0 ? <Empty>Nothing waiting for approval.</Empty> : (
          <table className="w-full">
            <thead><tr>
              {canEdit(me) && <th className="th w-8"><input type="checkbox" aria-label="Select all" checked={allSelected}
                onChange={() => setSelected(allSelected ? new Set() : new Set(ready.map((r) => r.run_id)))} /></th>}
              <th className="th">Appointment</th><th className="th">Patient</th><th className="th">Payer</th><th className="th">Notes</th><th className="th text-right">Patient portion</th></tr></thead>
            <tbody>
              {ready.map((s) => (
                <tr key={s.run_id} className="border-t border-slate-100 hover:bg-slate-50">
                  {canEdit(me) && <td className="td"><input type="checkbox" aria-label={`Select ${s.patient_name}`} checked={selected.has(s.run_id)} onChange={() => toggle(s.run_id)} /></td>}
                  <td className="td whitespace-nowrap">{dateTime(s.appointment_at)}<div className="text-xs text-slate-500">{s.codes.join(' ')}</div></td>
                  <td className="td"><Link className="font-medium text-brand-600 hover:underline" to={`/runs/${s.run_id}`}>{s.patient_name}</Link></td>
                  <td className="td">{s.payer_name}</td>
                  <td className="td text-slate-500">{s.flags.length ? s.flags.map((f) => f.message).join(' ') : 'No issues found'}</td>
                  <td className="td whitespace-nowrap text-right">{money(s.patient_portion)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </Page>
  )
}
