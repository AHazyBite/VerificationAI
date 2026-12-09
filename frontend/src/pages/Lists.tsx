import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, money, shortDate } from '../api'
import { Empty, Loading, Page, Severity, useLoad } from '../ui'

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

export function Huddle() {
  const [day, setDay] = useState(iso(new Date()))
  const { data, error } = useLoad(() => api.get(`/api/huddle?day=${day}`), [day])
  return (
    <Page title="Daily huddle sheet" sub={data ? shortDate(data.day) : ''}
      actions={<>
        <input className="input" type="date" aria-label="Day" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} />
        <a className="btn" href={`/api/huddle?day=${day}&format=pdf`} target="_blank" rel="noreferrer">Print PDF</a>
      </>}>
      <div className="card overflow-x-auto">
        {!data ? <Loading error={error} /> : data.rows.length === 0 ? <Empty>No appointments on this day.</Empty> : (
          <table className="w-full">
            <thead><tr><th className="th">Time</th><th className="th">Patient</th><th className="th">Procedures</th><th className="th">Verification</th><th className="th">Flags</th><th className="th">Pre-auth</th><th className="th text-right">Patient portion</th></tr></thead>
            <tbody>
              {data.rows.map((r: any) => (
                <tr key={r.appointment_id} className="border-t border-slate-100">
                  <td className="td whitespace-nowrap">{r.time}</td>
                  <td className="td">{r.run_id ? <Link className="font-medium text-brand-600 hover:underline" to={`/runs/${r.run_id}`}>{r.patient_name}</Link> : <Link className="font-medium text-brand-600 hover:underline" to={`/patients/${r.patient_id}`}>{r.patient_name}</Link>}
                    {r.is_new_patient && <span className="ml-1 text-xs font-semibold text-sky-700">New</span>}<div className="text-xs text-slate-500">{r.payer_name}</div></td>
                  <td className="td">{r.codes.join(' ')}</td>
                  <td className="td">{r.status_label}</td>
                  <td className="td">{r.flags.length === 0 ? <span className="text-slate-400">None</span> : r.flags.map((f: any, i: number) => <div key={i} className="mb-1 flex gap-2"><Severity level={f.severity} /><span>{f.message}</span></div>)}</td>
                  <td className="td">{r.preauth.map((p: any) => `${p.cdt_code} ${p.status}`).join(', ')}</td>
                  <td className="td whitespace-nowrap text-right">{money(r.patient_portion)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      <p className="mt-2 text-xs text-slate-500">Estimate, not a guarantee of payment.</p>
    </Page>
  )
}

export function Recall() {
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const query = [start && `start=${start}`, end && `end=${end}`].filter(Boolean).join('&')
  const { data, error } = useLoad(() => api.get(`/api/recall${query ? `?${query}` : ''}`), [query])
  return (
    <Page title="Recall eligibility" sub="Next date each patient is eligible for exams, cleanings and X-rays, from verified frequency limits and service history."
      actions={<>
        <label className="text-sm">Eligible from <input className="input" type="date" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label className="text-sm">to <input className="input" type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
        <a className="btn" href={`/api/recall?format=csv${query ? `&${query}` : ''}`}>Export CSV</a>
      </>}>
      <div className="card overflow-x-auto">
        {!data ? <Loading error={error} /> : data.length === 0 ? <Empty>No patients in this range.</Empty> : (
          <table className="w-full">
            <thead><tr><th className="th">Patient</th><th className="th">Service</th><th className="th">Plan limit</th><th className="th">Last done</th><th className="th">Next eligible</th></tr></thead>
            <tbody>
              {data.map((r: any, i: number) => (
                <tr key={i} className="border-t border-slate-100">
                  <td className="td"><Link className="font-medium text-brand-600 hover:underline" to={`/runs/${r.run_id}`}>{r.patient_name}</Link></td>
                  <td className="td">{r.service}</td><td className="td">{r.limit}</td>
                  <td className="td whitespace-nowrap">{r.last_code} · {shortDate(r.last_service)}</td>
                  <td className="td whitespace-nowrap font-medium">{shortDate(r.next_eligible)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Page>
  )
}

export function YearEnd() {
  const [min, setMin] = useState('')
  const { data, error } = useLoad(() => api.get(`/api/year-end${min ? `?min_remaining=${min}` : ''}`), [min])
  return (
    <Page title="Year-end benefits" sub="Patients with benefits left and treatment that is planned but not scheduled. For staff outreach; this tool does not contact patients."
      actions={<>
        <label className="text-sm">Minimum remaining $ <input className="input w-24" type="number" min={0} placeholder={data ? String(data.min_remaining) : ''} value={min} onChange={(e) => setMin(e.target.value)} /></label>
        <a className="btn" href={`/api/year-end?format=csv${min ? `&min_remaining=${min}` : ''}`}>Export CSV</a>
      </>}>
      <div className="card overflow-x-auto">
        {!data ? <Loading error={error} /> : data.rows.length === 0 ? <Empty>No patients match.</Empty> : (
          <table className="w-full">
            <thead><tr><th className="th">Patient</th><th className="th">Payer</th><th className="th text-right">Remaining</th><th className="th">Benefit year ends</th><th className="th">Unscheduled treatment</th><th className="th text-right">Treatment total</th></tr></thead>
            <tbody>
              {data.rows.map((r: any) => (
                <tr key={r.patient_id} className="border-t border-slate-100">
                  <td className="td"><Link className="font-medium text-brand-600 hover:underline" to={`/patients/${r.patient_id}`}>{r.patient_name}</Link></td>
                  <td className="td">{r.payer_name ?? ''}</td>
                  <td className="td text-right font-medium">{r.verified ? money(r.remaining) : <span className="font-normal italic text-slate-400">Not verified</span>}</td>
                  <td className="td whitespace-nowrap">{shortDate(r.benefit_year_ends)}</td>
                  <td className="td">{r.procedures.map((p: any) => `${p.code} ${p.description}`).join('; ')}</td>
                  <td className="td text-right">{money(r.treatment_total)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Page>
  )
}
