import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, dateTime, errorText, Me, money, shortDate } from '../api'
import { Empty, ErrorNote, Loading, Page, StatusPill, useLoad } from '../ui'

export function Patients() {
  const [q, setQ] = useState('')
  const [rows, setRows] = useState<any[] | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const timer = window.setTimeout(() => {
      api.get(`/api/patients?q=${encodeURIComponent(q)}`).then(setRows).catch((e) => setError(errorText(e)))
    }, 200)
    return () => window.clearTimeout(timer)
  }, [q])
  return (
    <Page title="Patients" sub="Search by name to check benefits or verify a same-day or new patient."
      actions={<input className="input w-64" type="search" aria-label="Search patients" placeholder="Search by name" value={q} onChange={(e) => setQ(e.target.value)} />}>
      <ErrorNote text={error} />
      <div className="card overflow-x-auto">
        {!rows ? <Loading /> : rows.length === 0 ? <Empty>No patients match.</Empty> : (
          <table className="w-full">
            <thead><tr><th className="th">Patient</th><th className="th">Primary payer</th><th className="th">Latest verification</th></tr></thead>
            <tbody>
              {rows.map((p) => (
                <tr key={p.id} className="border-t border-slate-100 hover:bg-slate-50">
                  <td className="td"><Link className="font-medium text-brand-600 hover:underline" to={`/patients/${p.id}`}>{p.name}</Link></td>
                  <td className="td">{p.payer_name ?? 'No insurance on file'}</td>
                  <td className="td">{p.last_run_id ? <Link to={`/runs/${p.last_run_id}`}><StatusPill status={p.last_status} /></Link> : <StatusPill status={null} />}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Page>
  )
}

export function PatientDetail({ me: _me }: { me: Me }) {
  const { id } = useParams()
  const navigate = useNavigate()
  const { data, error } = useLoad(() => api.get(`/api/patients/${id}`), [id])
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState('')
  if (!data) return <Loading error={error} />
  async function verify() {
    setBusy(true); setActionError('')
    try { navigate(`/runs/${(await api.post(`/api/patients/${id}/verify`, {})).run_id}`) }
    catch (e) { setActionError(errorText(e)) } finally { setBusy(false) }
  }
  return (
    <Page title={data.name} actions={<button className="btn-primary" disabled={busy} onClick={verify}>{busy ? 'Verifying…' : 'Verify now'}</button>}>
      <ErrorNote text={actionError} />
      <div className="grid gap-4 lg:grid-cols-2">
        <section className="card p-4">
          <h2 className="mb-2 text-sm font-semibold">Insurance on file</h2>
          {data.coverages.length === 0 ? <p className="text-sm text-slate-500">None.</p> : data.coverages.map((c: any) => (
            <div key={c.ordinal} className="mb-2 text-sm">
              <div className="font-medium">{c.ordinal === 1 ? 'Primary' : 'Secondary'}: {c.payer_name}</div>
              <div className="text-slate-600">{c.plan_name} · Group {c.group_number} · {c.relationship} · Member ID {c.member_id_masked}</div>
              {c.termination_date && <div className="text-red-700">Terminated {shortDate(c.termination_date)}</div>}
            </div>
          ))}
        </section>
        <section className="card p-4">
          <h2 className="mb-2 text-sm font-semibold">Verifications</h2>
          {data.runs.length === 0 ? <p className="text-sm text-slate-500">Not verified yet.</p> : (
            <ul className="space-y-1 text-sm">
              {data.runs.map((r: any) => <li key={r.run_id}><Link className="text-brand-600 hover:underline" to={`/runs/${r.run_id}`}>{shortDate(r.queued_at)} ({r.kind.replace('_', ' ')})</Link> <StatusPill status={r.status} /></li>)}
            </ul>
          )}
        </section>
        <section className="card p-4">
          <h2 className="mb-2 text-sm font-semibold">Appointments</h2>
          {data.appointments.length === 0 ? <p className="text-sm text-slate-500">None scheduled.</p> : (
            <ul className="space-y-1 text-sm">{data.appointments.map((a: any) => <li key={a.id}>{dateTime(a.starts_at)} · {a.provider} · {a.codes.join(' ')}</li>)}</ul>
          )}
        </section>
        <section className="card p-4">
          <h2 className="mb-2 text-sm font-semibold">Treatment plan</h2>
          {data.treatment_plan.length === 0 ? <p className="text-sm text-slate-500">Nothing planned.</p> : (
            <ul className="space-y-1 text-sm">{data.treatment_plan.map((t: any, i: number) => <li key={i}>{t.code} {t.description}{t.tooth ? ` (tooth ${t.tooth})` : ''} · {money(t.fee)} · {t.scheduled ? 'scheduled' : 'not scheduled'}</li>)}</ul>
          )}
          {data.preauth.length > 0 && <>
            <h2 className="mb-2 mt-4 text-sm font-semibold">Pre-authorizations</h2>
            <ul className="space-y-1 text-sm">{data.preauth.map((t: any) => <li key={t.id}>{t.cdt_code} {t.description}: <span className="font-medium">{t.status}</span></li>)}</ul>
          </>}
        </section>
      </div>
    </Page>
  )
}
