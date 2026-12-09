import { useCallback, useEffect, useRef, useState } from 'react'
import { NavLink, Route, Routes, useNavigate } from 'react-router-dom'
import { api, Me, setUnauthorizedHandler } from './api'
import Login from './pages/Login'
import Queue from './pages/Queue'
import RunDetail from './pages/RunDetail'
import { PatientDetail, Patients } from './pages/Patients'
import Preauth from './pages/Preauth'
import { Huddle, Recall, YearEnd } from './pages/Lists'
import Metrics from './pages/Metrics'
import Admin from './pages/Admin'

const NAV = [
  { to: '/', label: 'Exceptions' }, { to: '/huddle', label: 'Huddle sheet' }, { to: '/patients', label: 'Patients' },
  { to: '/preauth', label: 'Pre-auths' }, { to: '/recall', label: 'Recall' }, { to: '/year-end', label: 'Year-end' },
  { to: '/metrics', label: 'Metrics' },
]

export default function App() {
  const [me, setMe] = useState<Me | null>(null)
  const [checked, setChecked] = useState(false)
  const [notice, setNotice] = useState('')
  const navigate = useNavigate()

  const loadMe = useCallback(() => api.get<Me>('/api/auth/me').then(setMe).catch(() => setMe(null)).finally(() => setChecked(true)), [])
  useEffect(() => { loadMe() }, [loadMe])
  useEffect(() => setUnauthorizedHandler(() => { setMe(null); setNotice('Your session ended. Sign in again.') }), [])

  const signOut = useCallback(async (message = '') => {
    try { await api.post('/api/auth/logout') } catch { /* already signed out */ }
    setMe(null)
    setNotice(message)
    navigate('/')
  }, [navigate])

  // Idle timeout in the browser as well as on the server: sign out and clear
  // the screen after the configured minutes without input.
  const lastInput = useRef(Date.now())
  useEffect(() => {
    if (!me) return
    lastInput.current = Date.now()
    const touch = () => { lastInput.current = Date.now() }
    const events = ['mousedown', 'keydown', 'scroll', 'touchstart'] as const
    events.forEach((e) => window.addEventListener(e, touch, { passive: true }))
    const timer = window.setInterval(() => {
      if (Date.now() - lastInput.current > me.idle_minutes * 60_000) signOut('You were signed out after being idle.')
    }, 15_000)
    return () => { events.forEach((e) => window.removeEventListener(e, touch)); window.clearInterval(timer) }
  }, [me, signOut])

  if (!checked) return null
  if (!me) return <Login notice={notice} onDone={() => { setNotice(''); loadMe() }} />

  return (
    <div className="min-h-screen">
      <header className="no-print border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-2 px-6 py-3">
          <span className="font-semibold text-brand-600">Insurance Verification</span>
          <nav className="flex flex-wrap gap-1">
            {[...NAV, ...(me.role === 'admin' ? [{ to: '/admin', label: 'Admin' }] : [])].map((item) => (
              <NavLink key={item.to} to={item.to} end={item.to === '/'}
                className={({ isActive }) => `rounded-md px-2.5 py-1.5 text-sm font-medium ${isActive ? 'bg-brand-50 text-brand-700' : 'text-slate-600 hover:bg-slate-100'}`}>
                {item.label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3 text-sm text-slate-600">
            <span>{me.name} · {me.role.replace('_', ' ')}</span>
            <button className="btn" onClick={() => signOut()}>Sign out</button>
          </div>
        </div>
        {me.pms_adapter !== 'opendental' && (
          <div className="bg-amber-50 px-6 py-1 text-center text-xs text-amber-900">
            Demo mode: synthetic patients, mock Open Dental and mock payer responses. No real data.
          </div>
        )}
      </header>
      <Routes>
        <Route path="/" element={<Queue me={me} />} />
        <Route path="/runs/:id" element={<RunDetail me={me} />} />
        <Route path="/huddle" element={<Huddle />} />
        <Route path="/patients" element={<Patients />} />
        <Route path="/patients/:id" element={<PatientDetail me={me} />} />
        <Route path="/preauth" element={<Preauth me={me} />} />
        <Route path="/recall" element={<Recall />} />
        <Route path="/year-end" element={<YearEnd />} />
        <Route path="/metrics" element={<Metrics />} />
        {me.role === 'admin' && <Route path="/admin" element={<Admin me={me} />} />}
        <Route path="*" element={<p className="p-8 text-sm text-slate-500">Page not found.</p>} />
      </Routes>
    </div>
  )
}
