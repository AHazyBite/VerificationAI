import { FormEvent, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, canEdit, dateTime, errorText, Me, money, shortDate } from '../api'
import { ErrorNote, Loading, Page, Severity, StatusPill } from '../ui'

type Row = {
  path: string; label: string; value: any; display: string; unknown: boolean; source_label: string | null
  origin_label: string | null; confidence: number | null; as_of: string | null; snippet_id: number | null; required: boolean
  last_service?: { code: string; date: string }; next_eligible?: string | null
}
type DiffRow = {
  path: string; label: string; pms_display: string; new_display: string; source_label: string | null
  confidence: number | null; differs: boolean; writable: boolean; default_checked: boolean
}

const BOOL_PATHS = ['missing_tooth_clause', 'cob.other_coverage', 'downgrade.posterior_composite', 'downgrade.porcelain_crown_molar']

function confidenceText(c: number | null) {
  if (c === null || c === undefined) return ''
  return `${Math.round(c * 100)}%`
}

function FieldEditor({ row, onSave, onCancel }: { row: Row; onSave: (value: any) => Promise<void>; onCancel: () => void }) {
  const isFreq = row.path.startsWith('frequency.')
  const isBool = BOOL_PATHS.includes(row.path)
  const [text, setText] = useState(row.value === null || row.value === undefined || typeof row.value === 'object' ? (Array.isArray(row.value) ? row.value.join(', ') : '') : String(row.value))
  const [count, setCount] = useState(String(row.value?.count ?? 1))
  const [period, setPeriod] = useState(row.value?.period ?? 'months')
  const [months, setMonths] = useState(String(row.value?.months ?? 6))
  const [busy, setBusy] = useState(false)
  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    const value = isFreq ? { count: Number(count), period, months: period === 'months' ? Number(months) : undefined } : text
    try { await onSave(value) } finally { setBusy(false) }
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-center gap-1.5">
      {isFreq ? (
        <>
          <input className="input w-14" aria-label="Count" type="number" min={1} value={count} onChange={(e) => setCount(e.target.value)} />
          <span className="text-xs">per</span>
          {period === 'months' && <input className="input w-14" aria-label="Months" type="number" min={1} value={months} onChange={(e) => setMonths(e.target.value)} />}
          <select className="input" aria-label="Period" value={period} onChange={(e) => setPeriod(e.target.value)}>
            <option value="months">months</option><option value="calendar_year">calendar year</option>
            <option value="benefit_year">benefit year</option><option value="lifetime">lifetime</option>
          </select>
        </>
      ) : isBool ? (
        <select className="input" aria-label={row.label} value={text} onChange={(e) => setText(e.target.value)}>
          <option value="">Unknown</option><option value="true">Yes</option><option value="false">No</option>
        </select>
      ) : (
        <input className="input w-40" aria-label={row.label} autoFocus value={text} onChange={(e) => setText(e.target.value)}
          placeholder={row.path.startsWith('coinsurance.') ? 'Plan pays %' : row.path.endsWith('_date') ? 'YYYY-MM-DD' : ''} />
      )}
      <button className="btn-primary" disabled={busy}>Save</button>
      <button type="button" className="btn" onClick={onCancel}>Cancel</button>
    </form>
  )
}

function GapFill({ run, onResult }: { run: any; onResult: (resp: any) => void }) {
  const [inputType, setInputType] = useState('trellis')
  const [text, setText] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true); setError('')
    try {
      let resp
      if (inputType === 'pdf' || file) {
        if (!file) { setError('Choose a file to upload.'); return }
        const form = new FormData()
        form.append('input_type', inputType)
        form.append('file', file)
        resp = await api.upload(`/api/runs/${run.run_id}/gap-fill/upload`, form)
      } else {
        resp = await api.post(`/api/runs/${run.run_id}/gap-fill/paste`, { input_type: inputType, text })
      }
      setText(''); setFile(null)
      onResult(resp)
    } catch (err) { setError(errorText(err)) } finally { setBusy(false) }
  }
  async function dismiss() {
    setBusy(true); setError('')
    try { onResult({ run: await api.post(`/api/gap-tasks/${run.gap_fill.task_id}/dismiss`), dismissed: true }) }
    catch (err) { setError(errorText(err)) } finally { setBusy(false) }
  }
  return (
    <section className="card mb-4 border-violet-200 p-4">
      <h2 className="text-sm font-semibold">Gap-fill: get these from {run.payer_name}</h2>
      <ul className="mt-1 list-disc pl-5 text-sm">
        {run.gap_fill.missing.map((m: any) => <li key={m.path}>{m.label}</li>)}
      </ul>
      <p className="mt-2 text-xs text-slate-500">Look these up yourself in Vyne Trellis or the payer portal, then paste the text or upload the PDF here. This tool does not sign in to any website. Anything not found stays Unknown.</p>
      <ErrorNote text={error} />
      <form onSubmit={submit} className="mt-3 space-y-2">
        <div className="flex flex-wrap items-center gap-3 text-sm">
          {[['trellis', 'Trellis ClearCoverage paste'], ['portal', 'Payer portal paste'], ['pdf', 'PDF upload']].map(([value, label]) => (
            <label key={value} className="flex items-center gap-1.5"><input type="radio" name="input_type" value={value} checked={inputType === value} onChange={() => { setInputType(value); setFile(null) }} />{label}</label>
          ))}
        </div>
        {inputType === 'pdf'
          ? <input type="file" accept="application/pdf" aria-label="Benefits PDF" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="block text-sm" />
          : <textarea className="input h-32 w-full font-mono text-xs" aria-label="Pasted benefits text" value={text} onChange={(e) => setText(e.target.value)} placeholder="Paste the benefits text here" />}
        <div className="flex gap-2">
          <button className="btn-primary" disabled={busy || (inputType === 'pdf' ? !file : !text.trim())}>Read benefits</button>
          <button type="button" className="btn" disabled={busy} onClick={dismiss}>Leave as Unknown</button>
        </div>
      </form>
    </section>
  )
}

export default function RunDetail({ me }: { me: Me }) {
  const { id } = useParams()
  const navigate = useNavigate()
  const [run, setRun] = useState<any>(null)
  const [error, setError] = useState('')
  const [actionError, setActionError] = useState('')
  const [note, setNote] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [checked, setChecked] = useState<Set<string>>(new Set())
  const [snippet, setSnippet] = useState<{ label: string; text: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const editable = canEdit(me) && run && (run.status === 'needs_review' || run.status === 'ready_to_approve')

  function accept(detail: any) {
    setRun(detail)
    setChecked(new Set(detail.diff.filter((d: DiffRow) => d.default_checked).map((d: DiffRow) => d.path)))
  }
  useEffect(() => {
    setRun(null); setError(''); setNote(''); setActionError('')
    api.get(`/api/runs/${id}`).then(accept).catch((e) => setError(errorText(e)))
  }, [id])

  // Review-time heartbeat: counts only while this tab is visible.
  useEffect(() => {
    if (!editable) return
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') api.post(`/api/runs/${id}/review-time`, { seconds: 15 }).catch(() => {})
    }, 15_000)
    return () => window.clearInterval(timer)
  }, [id, editable])

  const blockers = useMemo(() => (run?.flags ?? []).filter((f: any) => f.severity === 'block'), [run])
  if (!run) return <Loading error={error} />

  async function saveField(path: string, value: any) {
    setActionError('')
    try { accept(await api.post(`/api/runs/${id}/fields`, { path, value })); setEditing(null) }
    catch (e) { setActionError(errorText(e)) }
  }
  async function showSnippet(row: Row) {
    try { setSnippet({ label: row.label, text: (await api.get(`/api/snippets/${row.snippet_id}`)).text }) }
    catch (e) { setActionError(errorText(e)) }
  }
  async function approve() {
    setBusy(true); setActionError('')
    try {
      const resp = await api.post(`/api/runs/${id}/approve`, { checked_fields: [...checked] })
      accept(await api.get(`/api/runs/${id}`))
      const n = resp.checked_fields.length
      setNote(resp.written_to_pms
        ? `Approved. ${n} field${n === 1 ? '' : 's'} written to Open Dental and the plan marked verified.`
        : 'Approved. Nothing was written to Open Dental because write-back is turned off.')
    } catch (e) { setActionError(errorText(e)) } finally { setBusy(false) }
  }
  async function reverify() {
    setBusy(true); setActionError('')
    try {
      const resp = await api.post(`/api/patients/${run.patient_id}/verify`, run.appointment_id ? { appointment_id: run.appointment_id } : {})
      navigate(`/runs/${resp.run_id}`)
    } catch (e) { setActionError(errorText(e)) } finally { setBusy(false) }
  }
  function gapResult(resp: any) {
    accept(resp.run)
    if (resp.dismissed) { setNote('Gap-fill closed. Missing fields stay Unknown.'); return }
    const parts = [`Filled ${resp.filled.length} requested field${resp.filled.length === 1 ? '' : 's'}.`]
    if (resp.also_captured?.length) parts.push(`Also saved ${resp.also_captured.length} other plan field${resp.also_captured.length === 1 ? '' : 's'} for this group.`)
    if (resp.still_missing.length) parts.push(`${resp.still_missing.length} still missing.`)
    setNote(parts.join(' '))
  }

  return (
    <Page title={run.patient_name}
      sub={<>{dateTime(run.appointment_at)} · {run.payer_name} · Group {run.group_number} · <StatusPill status={run.status} /></>}
      actions={<>
        <Link className="btn" to={`/patients/${run.patient_id}`}>Patient</Link>
        <a className="btn" href={`/api/runs/${run.run_id}/pdf`} target="_blank" rel="noreferrer">Breakdown PDF</a>
        <button className="btn" disabled={busy} onClick={reverify}>Verify again now</button>
      </>}>
      <ErrorNote text={actionError} />
      {note && <p role="status" className="mb-3 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{note}</p>}

      <section className="card mb-4 p-4">
        <h2 className="mb-2 text-sm font-semibold">Flags</h2>
        {run.flags.length === 0 ? <p className="text-sm text-slate-500">No issues found for the scheduled procedures.</p> : (
          <ul className="space-y-1.5">
            {run.flags.map((f: any, i: number) => <li key={i} className="flex gap-2 text-sm"><Severity level={f.severity} /><span>{f.message}</span></li>)}
          </ul>
        )}
      </section>

      {run.gap_fill && editable && <GapFill run={run} onResult={gapResult} />}
      {run.gap_fill && !editable && <p className="card mb-4 p-4 text-sm">Waiting on the insurance coordinator for: {run.gap_fill.missing.map((m: any) => m.label).join('; ')}.</p>}

      {run.estimate && (
        <section className="card mb-4 overflow-x-auto">
          <h2 className="border-b border-slate-200 px-3 py-2 text-sm font-semibold">Patient cost estimate</h2>
          <table className="w-full">
            <thead><tr><th className="th">Procedure</th><th className="th text-right">Fee</th><th className="th text-right">Plan pays</th><th className="th text-right">Deductible</th><th className="th text-right">Insurance</th><th className="th text-right">Patient</th></tr></thead>
            <tbody>
              {run.estimate.lines.map((l: any, i: number) => (
                <tr key={i} className="border-t border-slate-100">
                  <td className="td">{l.code} {l.description}{l.tooth ? ` (tooth ${l.tooth})` : ''}
                    {l.notes?.map((n: string, j: number) => <div key={j} className="text-xs text-slate-500">{n}</div>)}
                    {l.missing?.length > 0 && <div className="text-xs text-amber-800">Cannot estimate: missing {l.missing.join(', ').replace(/_/g, ' ')}</div>}</td>
                  <td className="td text-right">{money(l.fee)}</td>
                  <td className="td text-right">{l.plan_pct === null || l.plan_pct === undefined ? 'Unknown' : `${l.plan_pct}%`}</td>
                  <td className="td text-right">{money(l.deductible_applied)}</td>
                  <td className="td text-right">{money(l.insurance)}</td>
                  <td className="td text-right font-medium">{money(l.patient)}</td>
                </tr>
              ))}
              <tr className="border-t border-slate-300 font-semibold">
                <td className="td">Total</td><td className="td text-right">{money(run.estimate.total_fee)}</td><td className="td" /><td className="td" />
                <td className="td text-right">{money(run.estimate.insurance_total)}</td><td className="td text-right">{money(run.estimate.patient_total)}</td>
              </tr>
            </tbody>
          </table>
          <p className="border-t border-slate-200 px-3 py-2 text-xs text-slate-600">{run.estimate.disclaimer}</p>
        </section>
      )}

      <div className="mb-4 grid gap-4 lg:grid-cols-2">
        {run.sections.map((section: { title: string; rows: Row[] }) => (
          <section key={section.title} className="card overflow-x-auto">
            <h2 className="border-b border-slate-200 px-3 py-2 text-sm font-semibold">{section.title}</h2>
            <table className="w-full">
              <tbody>
                {section.rows.map((row) => (
                  <tr key={row.path} className="border-t border-slate-100 first:border-t-0">
                    <td className="td w-2/5 text-slate-600">{row.label}{row.required && row.unknown && <span className="ml-1 text-xs font-semibold text-amber-800">needed</span>}</td>
                    <td className="td">
                      {editing === row.path ? <FieldEditor row={row} onSave={(v) => saveField(row.path, v)} onCancel={() => setEditing(null)} /> : (
                        <>
                          <span className={row.unknown ? 'italic text-slate-400' : 'font-medium'}>{row.display}</span>
                          {row.last_service && <div className="text-xs text-slate-500">Last {row.last_service.code} on {shortDate(row.last_service.date)}{row.next_eligible ? ` · next eligible ${shortDate(row.next_eligible)}` : ''}</div>}
                          {!row.unknown && (
                            <div className="text-xs text-slate-500">
                              {row.source_label}{row.origin_label && row.origin_label !== row.source_label ? ` (first from ${row.origin_label})` : ''}
                              {row.confidence !== null && row.confidence < 1 ? ` · confidence ${confidenceText(row.confidence)}` : ''}
                              {row.snippet_id && <> · <button className="underline" onClick={() => showSnippet(row)}>show source text</button></>}
                            </div>
                          )}
                        </>
                      )}
                    </td>
                    <td className="td w-10 text-right">{editable && editing !== row.path && <button className="text-xs text-brand-600 hover:underline" aria-label={`Edit ${row.label}`} onClick={() => setEditing(row.path)}>Edit</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        ))}
      </div>

      {run.preauth?.length > 0 && (
        <section className="card mb-4 p-4">
          <h2 className="mb-2 text-sm font-semibold">Pre-authorizations for this patient</h2>
          <ul className="space-y-1 text-sm">
            {run.preauth.map((t: any) => <li key={t.id}>{t.cdt_code} {t.description}{t.tooth ? ` (tooth ${t.tooth})` : ''}: <span className="font-medium">{t.status}</span>{t.expires_on ? `, expires ${shortDate(t.expires_on)}` : ''}</li>)}
          </ul>
          <Link className="mt-2 inline-block text-sm text-brand-600 underline" to="/preauth">Update in the pre-auth tracker</Link>
        </section>
      )}

      <section className="card overflow-x-auto">
        <div className="border-b border-slate-200 px-3 py-2">
          <h2 className="text-sm font-semibold">Write-back to Open Dental</h2>
          <p className="text-xs text-slate-500">Only checked fields are written, and only when you approve.{!me.od_write_enabled && ' Writing to Open Dental is turned off; approving saves the PDF and records the approval here only.'}</p>
        </div>
        <table className="w-full">
          <thead><tr><th className="th w-8">Write</th><th className="th">Field</th><th className="th">Open Dental now</th><th className="th">New value</th><th className="th">Source</th><th className="th">Confidence</th></tr></thead>
          <tbody>
            {run.diff.map((d: DiffRow) => (
              <tr key={d.path} className={`border-t border-slate-100 ${d.differs ? 'bg-amber-50/60' : ''}`}>
                <td className="td"><input type="checkbox" aria-label={`Write ${d.label}`} disabled={!editable || !d.writable} checked={checked.has(d.path)}
                  onChange={() => setChecked((prev) => { const next = new Set(prev); next.has(d.path) ? next.delete(d.path) : next.add(d.path); return next })} /></td>
                <td className="td">{d.label}</td>
                <td className="td">{d.pms_display}</td>
                <td className={`td ${d.differs ? 'font-semibold' : ''}`}>{d.new_display}</td>
                <td className="td text-slate-600">{d.source_label}</td>
                <td className="td text-slate-600">{confidenceText(d.confidence)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="flex flex-wrap items-center gap-3 border-t border-slate-200 px-3 py-3">
          {run.status === 'approved' ? (
            <p className="text-sm text-slate-600">Approved {shortDate(run.approved_at)}. {run.written_fields?.length ?? 0} fields written to Open Dental.</p>
          ) : editable ? (
            <>
              <button className="btn-primary" disabled={busy || !!run.gap_fill} onClick={approve}>Approve{me.od_write_enabled ? ` and write ${checked.size} field${checked.size === 1 ? '' : 's'}` : ''}</button>
              {run.gap_fill && <span className="text-sm text-slate-600">Finish the gap-fill above, or leave the fields as Unknown, before approving.</span>}
              {!run.gap_fill && blockers.length > 0 && <span className="text-sm text-red-700">This verification has a blocking flag. Approve only if you have confirmed it.</span>}
            </>
          ) : <p className="text-sm text-slate-600">Only a coordinator or admin can approve.</p>}
        </div>
      </section>

      {snippet && (
        <div className="fixed inset-0 z-10 flex items-center justify-center bg-slate-900/40 p-4" onClick={() => setSnippet(null)}>
          <div role="dialog" aria-label="Source text" className="card max-w-xl p-4" onClick={(e) => e.stopPropagation()}>
            <h3 className="mb-2 text-sm font-semibold">Source text for {snippet.label}</h3>
            <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded bg-slate-100 p-3 text-xs">{snippet.text}</pre>
            <button className="btn mt-3" onClick={() => setSnippet(null)}>Close</button>
          </div>
        </div>
      )}
    </Page>
  )
}
