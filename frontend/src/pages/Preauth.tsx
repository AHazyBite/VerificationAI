import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, canEdit, errorText, Me, shortDate } from '../api'
import { Empty, ErrorNote, Loading, Page, useLoad } from '../ui'

const STATUSES = ['needed', 'sent', 'approved', 'denied', 'expired']

export default function Preauth({ me }: { me: Me }) {
  const [filter, setFilter] = useState('open')
  const { data, error, reload } = useLoad(() => api.get(`/api/preauth${filter === 'all' ? '' : `?status=${filter}`}`), [filter])
  const [actionError, setActionError] = useState('')
  const edit = canEdit(me)
  async function update(id: number, change: Record<string, unknown>) {
    setActionError('')
    try { await api.patch(`/api/preauth/${id}`, change); await reload() } catch (e) { setActionError(errorText(e)) }
  }
  return (
    <Page title="Pre-authorization tracker"
      sub="Tracks status only. Pre-authorizations are submitted by staff in the payer portal or clearinghouse, never by this tool."
      actions={<select className="input" aria-label="Filter" value={filter} onChange={(e) => setFilter(e.target.value)}>
        <option value="open">Open (needed or sent)</option>{STATUSES.map((s) => <option key={s} value={s}>{s[0].toUpperCase() + s.slice(1)}</option>)}<option value="all">All</option>
      </select>}>
      <ErrorNote text={actionError} />
      <div className="card overflow-x-auto">
        {!data ? <Loading error={error} /> : data.tasks.length === 0 ? <Empty>No pre-authorizations in this view.</Empty> : (
          <table className="w-full">
            <thead><tr><th className="th">Patient</th><th className="th">Procedure</th><th className="th">Status</th><th className="th">Owner</th><th className="th">Sent</th><th className="th">Decided</th><th className="th">Expires</th><th className="th">Notes</th></tr></thead>
            <tbody>
              {data.tasks.map((t: any) => (
                <tr key={t.id} className={`border-t border-slate-100 ${t.overdue ? 'bg-amber-50' : ''}`}>
                  <td className="td"><Link className="font-medium text-brand-600 hover:underline" to={t.run_id ? `/runs/${t.run_id}` : `/patients/${t.patient_id}`}>{t.patient_name}</Link>
                    {t.overdue && <div className="text-xs font-semibold text-amber-800">Open more than {data.reminder_days} days</div>}</td>
                  <td className="td">{t.cdt_code} {t.description}{t.tooth ? ` (tooth ${t.tooth})` : ''}</td>
                  <td className="td">{edit ? (
                    <select className="input" aria-label={`Status for ${t.patient_name} ${t.cdt_code}`} value={t.status} onChange={(e) => update(t.id, { status: e.target.value })}>
                      {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
                    </select>) : t.status}</td>
                  <td className="td">{edit ? (
                    <select className="input" aria-label="Owner" value={t.owner_id ?? ''} onChange={(e) => update(t.id, { owner_id: e.target.value ? Number(e.target.value) : null })}>
                      <option value="">Unassigned</option>{data.users.map((u: any) => <option key={u.id} value={u.id}>{u.name}</option>)}
                    </select>) : t.owner_name ?? 'Unassigned'}</td>
                  <td className="td whitespace-nowrap">{shortDate(t.sent_on)}</td>
                  <td className="td whitespace-nowrap">{shortDate(t.decided_on)}</td>
                  <td className="td">{edit ? <input className="input" type="date" aria-label="Expires" defaultValue={t.expires_on ?? ''} onBlur={(e) => e.target.value !== (t.expires_on ?? '') && update(t.id, { expires_on: e.target.value || null })} /> : shortDate(t.expires_on)}</td>
                  <td className="td">{edit ? <input className="input w-48" aria-label="Notes" maxLength={2000} defaultValue={t.notes ?? ''} onBlur={(e) => e.target.value !== (t.notes ?? '') && update(t.id, { notes: e.target.value })} /> : t.notes}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Page>
  )
}
