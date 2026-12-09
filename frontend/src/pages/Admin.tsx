import { FormEvent, useState } from 'react'
import { api, errorText, Me } from '../api'
import { ErrorNote, Loading, Page, useLoad } from '../ui'

const SETTING_LABELS: Record<string, string> = {
  primary_days_min: 'Nightly run: verify appointments from this many days out',
  primary_days_max: 'Nightly run: through this many days out',
  plan_cache_ttl_days: 'Reuse plan-level benefits for (days)',
  retention_days: 'Keep raw payer responses and uploads for (days)',
  preauth_reminder_days: 'Remind about open pre-auths after (days)',
  yearend_min_remaining: 'Year-end list: minimum remaining benefit ($)',
}
const STCS: [string, string][] = [['23', 'Diagnostic'], ['41', 'Preventive'], ['25', 'Restorative'], ['26', 'Endodontics'], ['24', 'Periodontics'],
  ['36', 'Crowns'], ['39', 'Prosthodontics'], ['40', 'Oral surgery'], ['38', 'Orthodontics']]

function SettingsTab() {
  const { data, error, reload } = useLoad(() => api.get('/api/settings'), [])
  const [values, setValues] = useState<Record<string, string>>({})
  const [msg, setMsg] = useState(''); const [err, setErr] = useState('')
  if (!data) return <Loading error={error} />
  async function save(e: FormEvent) {
    e.preventDefault(); setMsg(''); setErr('')
    const changed = Object.fromEntries(Object.entries(values).filter(([, v]) => v !== '').map(([k, v]) => [k, Number(v)]))
    try { await api.put('/api/settings', { values: changed }); setValues({}); await reload(); setMsg('Saved.') } catch (e2) { setErr(errorText(e2)) }
  }
  async function toggleStc(payer: any, code: string) {
    setErr('')
    const next = payer.extra_stcs.includes(code) ? payer.extra_stcs.filter((c: string) => c !== code) : [...payer.extra_stcs, code]
    try { await api.patch(`/api/payers/${payer.id}`, { extra_stcs: next }); await reload() } catch (e2) { setErr(errorText(e2)) }
  }
  return (
    <>
      <ErrorNote text={err} />
      <form onSubmit={save} className="card mb-4 p-4">
        <h2 className="mb-3 text-sm font-semibold">Timing and retention</h2>
        <div className="grid gap-3 sm:grid-cols-2">
          {Object.keys(data.values).map((key) => (
            <label key={key} className="text-sm">{SETTING_LABELS[key] ?? key}
              <input className="input mt-1 block w-32" type="number" min={data.limits[key][0]} max={data.limits[key][1]}
                value={values[key] ?? String(data.values[key])} onChange={(e) => setValues({ ...values, [key]: e.target.value })} />
            </label>
          ))}
        </div>
        <div className="mt-3 flex items-center gap-3"><button className="btn-primary">Save</button>{msg && <span role="status" className="text-sm text-emerald-700">{msg}</span>}</div>
        <p className="mt-3 text-xs text-slate-500">Nightly run starts at {data.nightly_hour}:00 ({data.timezone}). Connections: Open Dental = {data.adapters.pms}, eligibility = {data.adapters.eligibility}, document reader = {data.adapters.extractor}, writing to Open Dental is {data.adapters.od_write_enabled ? 'on' : 'off'}. These are set in the server configuration.</p>
      </form>
      <section className="card overflow-x-auto">
        <div className="border-b border-slate-200 px-3 py-2"><h2 className="text-sm font-semibold">Service type codes per payer</h2>
          <p className="text-xs text-slate-500">Code 35 (general dental) is always sent. Turn on extra category codes only for payers that answer them.</p></div>
        <table className="w-full">
          <thead><tr><th className="th">Payer</th><th className="th">Payer ID</th>{STCS.map(([code, label]) => <th key={code} className="th text-center" title={label}>{code}<div className="font-normal normal-case">{label}</div></th>)}</tr></thead>
          <tbody>{data.payers.map((p: any) => (
            <tr key={p.id} className="border-t border-slate-100"><td className="td font-medium">{p.name}</td><td className="td">{p.payer_id}</td>
              {STCS.map(([code, label]) => <td key={code} className="td text-center"><input type="checkbox" aria-label={`${p.name} ${label}`} checked={p.extra_stcs.includes(code)} onChange={() => toggleStc(p, code)} /></td>)}</tr>
          ))}</tbody>
        </table>
      </section>
    </>
  )
}

function UsersTab({ me }: { me: Me }) {
  const { data, error, reload } = useLoad(() => api.get('/api/users'), [])
  const [form, setForm] = useState({ email: '', name: '', role: 'front_desk', password: '' })
  const [err, setErr] = useState('')
  if (!data) return <Loading error={error} />
  async function add(e: FormEvent) {
    e.preventDefault(); setErr('')
    try { await api.post('/api/users', form); setForm({ email: '', name: '', role: 'front_desk', password: '' }); await reload() } catch (e2) { setErr(errorText(e2)) }
  }
  async function change(id: number, body: Record<string, unknown>) {
    setErr('')
    try { await api.patch(`/api/users/${id}`, body); await reload() } catch (e2) { setErr(errorText(e2)) }
  }
  return (
    <>
      <ErrorNote text={err} />
      <section className="card mb-4 overflow-x-auto">
        <table className="w-full">
          <thead><tr><th className="th">Name</th><th className="th">Email</th><th className="th">Role</th><th className="th">Two-step sign-in</th><th className="th">Status</th><th className="th" /></tr></thead>
          <tbody>{data.map((u: any) => (
            <tr key={u.id} className="border-t border-slate-100">
              <td className="td font-medium">{u.name}</td><td className="td">{u.email}</td>
              <td className="td"><select className="input" aria-label={`Role for ${u.name}`} value={u.role} disabled={u.id === me.id} onChange={(e) => change(u.id, { role: e.target.value })}>
                <option value="admin">admin</option><option value="coordinator">coordinator</option><option value="front_desk">front desk</option></select></td>
              <td className="td">{u.mfa_enrolled ? 'Set up' : 'Sets up at next sign-in'}</td>
              <td className="td">{!u.is_active ? 'Deactivated' : u.locked ? 'Locked' : 'Active'}</td>
              <td className="td space-x-2 whitespace-nowrap text-right">
                {u.locked && <button className="btn" onClick={() => change(u.id, { unlock: true })}>Unlock</button>}
                {u.mfa_enrolled && u.id !== me.id && <button className="btn" onClick={() => change(u.id, { reset_mfa: true })}>Reset two-step</button>}
                {u.id !== me.id && <button className="btn" onClick={() => change(u.id, { is_active: !u.is_active })}>{u.is_active ? 'Deactivate' : 'Reactivate'}</button>}
              </td>
            </tr>
          ))}</tbody>
        </table>
      </section>
      <form onSubmit={add} className="card flex flex-wrap items-end gap-3 p-4" autoComplete="off">
        <label className="text-sm">Name<input className="input mt-1 block" required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
        <label className="text-sm">Email<input className="input mt-1 block" type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></label>
        <label className="text-sm">Role<select className="input mt-1 block" value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
          <option value="front_desk">front desk</option><option value="coordinator">coordinator</option><option value="admin">admin</option></select></label>
        <label className="text-sm">Temporary password (12+ characters)<input className="input mt-1 block" type="password" required minLength={12} autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></label>
        <button className="btn-primary">Add user</button>
      </form>
    </>
  )
}

function AuditTab() {
  const { data, error } = useLoad(() => api.get('/api/audit?limit=300'), [])
  if (!data) return <Loading error={error} />
  return (
    <>
      <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${data.chain_ok ? 'border-emerald-200 bg-emerald-50 text-emerald-800' : 'border-red-200 bg-red-50 text-red-800'}`}>
        {data.chain_ok ? 'Audit log integrity check passed: no entries have been changed or removed.' : `Audit log integrity check FAILED at entry ${data.first_bad_row}. Treat this as a security incident.`}
      </p>
      <section className="card overflow-x-auto">
        <table className="w-full">
          <thead><tr><th className="th">When</th><th className="th">User</th><th className="th">Action</th><th className="th">Record</th><th className="th">Detail</th></tr></thead>
          <tbody>{data.rows.map((r: any) => (
            <tr key={r.id} className="border-t border-slate-100">
              <td className="td whitespace-nowrap">{new Date(r.ts).toLocaleString('en-US')}</td><td className="td">{r.user ?? 'System'}</td>
              <td className="td">{r.action.replace(/_/g, ' ')}</td><td className="td">{r.entity_type ? `${r.entity_type.replace(/_/g, ' ')} ${r.entity_id ?? ''}` : ''}</td>
              <td className="td font-mono text-xs text-slate-600">{r.detail ? JSON.stringify(r.detail) : ''}</td>
            </tr>
          ))}</tbody>
        </table>
      </section>
    </>
  )
}

export default function Admin({ me }: { me: Me }) {
  const [tab, setTab] = useState<'settings' | 'users' | 'audit'>('settings')
  return (
    <Page title="Admin" actions={(['settings', 'users', 'audit'] as const).map((t) => (
      <button key={t} className={tab === t ? 'btn-primary' : 'btn'} onClick={() => setTab(t)}>{t === 'audit' ? 'Audit log' : t[0].toUpperCase() + t.slice(1)}</button>))}>
      {tab === 'settings' ? <SettingsTab /> : tab === 'users' ? <UsersTab me={me} /> : <AuditTab />}
    </Page>
  )
}
