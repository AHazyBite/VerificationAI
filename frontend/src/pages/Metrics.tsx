import { useState } from 'react'
import { api, shortDate } from '../api'
import { Empty, Loading, Page, useLoad } from '../ui'

const pct = (v: number | null) => (v === null || v === undefined ? 'No data' : `${v}%`)

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return <div className="card p-4"><div className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</div>
    <div className="mt-1 text-2xl font-semibold">{value}</div>{hint && <div className="text-xs text-slate-500">{hint}</div>}</div>
}

export default function Metrics() {
  const [weeks, setWeeks] = useState(8)
  const { data, error } = useLoad(() => Promise.all([api.get(`/api/metrics?weeks=${weeks}`), api.get(`/api/scorecard?weeks=${weeks}`)]), [weeks])
  if (!data) return <Loading error={error} />
  const [m, card] = data
  const maxWeek = Math.max(1, ...m.verifications_per_week.map((w: any) => w.count))
  return (
    <Page title="Metrics and payer scorecard"
      actions={<select className="input" aria-label="Period" value={weeks} onChange={(e) => setWeeks(Number(e.target.value))}>
        {[4, 8, 12, 26, 52].map((w) => <option key={w} value={w}>Last {w} weeks</option>)}</select>}>
      <div className="mb-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Tile label="Verifications run" value={String(m.total_runs)} hint={`${m.approved} approved`} />
        <Tile label="Median staff time" value={m.median_human_minutes === null ? 'No data' : `${m.median_human_minutes} min`} hint="Per approved verification, screen open" />
        <Tile label="Median end to end" value={m.median_end_to_end_hours === null ? 'No data' : `${m.median_end_to_end_hours.toFixed(1)} h`} hint="Queued to approved" />
        <Tile label="Exception rate" value={m.exception_rate === null ? 'No data' : `${Math.round(m.exception_rate * 100)}%`} hint="Needed a person" />
      </div>
      <div className="mb-4 grid gap-4 lg:grid-cols-2">
        <section className="card p-4">
          <h2 className="mb-2 text-sm font-semibold">Verifications approved per week</h2>
          {m.verifications_per_week.length === 0 ? <Empty>Nothing approved yet.</Empty> : m.verifications_per_week.map((w: any) => (
            <div key={w.week_of} className="mb-1.5 flex items-center gap-2 text-sm">
              <span className="w-28 shrink-0 text-slate-600">{shortDate(w.week_of)}</span>
              <svg className="h-4 w-2/3" role="img" aria-label={`${w.count} approved`}><rect className="fill-brand-500" rx="3" height="100%" width={`${(w.count / maxWeek) * 100}%`} /></svg>
              <span className="font-medium">{w.count}</span>
            </div>
          ))}
        </section>
        <section className="card overflow-x-auto">
          <h2 className="border-b border-slate-200 px-3 py-2 text-sm font-semibold">Fields most often missing from the 271</h2>
          {m.top_missing_fields.length === 0 ? <Empty>No missing fields.</Empty> : (
            <table className="w-full"><thead><tr><th className="th">Payer</th><th className="th">Field</th><th className="th text-right">Times missing</th></tr></thead>
              <tbody>{m.top_missing_fields.map((t: any, i: number) => <tr key={i} className="border-t border-slate-100"><td className="td">{t.payer_name}</td><td className="td">{t.label}</td><td className="td text-right">{t.count}</td></tr>)}</tbody></table>
          )}
        </section>
      </div>
      <section className="card overflow-x-auto">
        <h2 className="border-b border-slate-200 px-3 py-2 text-sm font-semibold">Payer scorecard</h2>
        <table className="w-full">
          <thead><tr><th className="th">Payer</th><th className="th text-right">Runs</th><th className="th text-right">Fields from 271</th><th className="th text-right">Runs needing gap-fill</th><th className="th">Where the fields came from</th><th className="th text-right">Median review</th><th className="th text-right">Error rate</th></tr></thead>
          <tbody>
            {card.map((p: any) => (
              <tr key={p.payer_id} className="border-t border-slate-100">
                <td className="td font-medium">{p.payer_name}</td><td className="td text-right">{p.runs}</td>
                <td className="td text-right">{pct(p.pct_fields_from_271)}</td><td className="td text-right">{pct(p.pct_runs_needing_gap_fill)}</td>
                <td className="td text-slate-600">{p.supplied_by.map((s: any) => `${s.source} ${s.pct}%`).join(' · ')}</td>
                <td className="td text-right">{p.median_review_minutes === null ? 'No data' : `${p.median_review_minutes} min`}</td>
                <td className="td text-right">{pct(p.error_rate)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </Page>
  )
}
