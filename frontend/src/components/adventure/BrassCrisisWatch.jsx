import { useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import '../../styles/p2-exploration-map.css'

function urgency(deadlines, tension, risk) {
  const danger = String(tension ?? '').toLowerCase()
  if (deadlines.some(item => item.urgency === 'imminent' || item.remaining_minutes <= 15)
      || /迫在眉睫|危急|极高|致命|imminent|critical/.test(danger)) return 'imminent'
  if (deadlines.some(item => item.urgency === 'pressing' || item.remaining_minutes <= 60)
      || /高危|危险|紧张|激烈|高度|^高$|high|pressing/.test(danger)) return 'pressing'
  return deadlines.length || risk || /不安|警惕|中等|medium|watchful/.test(danger) ? 'watchful' : 'calm'
}

function Dial({ minutes }) {
  const gradient = useId()
  return <svg className="brass-dial" viewBox="-24 -30 48 54" aria-hidden="true">
    <defs>
      <linearGradient id={gradient} x2="0.85" y2="1">
        <stop stopColor="#815127" /><stop offset=".34" stopColor="#ffe4a1" />
        <stop offset=".68" stopColor="#ac732e" /><stop offset="1" stopColor="#f2d6a2" />
      </linearGradient>
    </defs>
    <g stroke={`url(#${gradient})`} fill="#211a14">
      <circle cy="-24" r="4.5" strokeWidth="2" /><circle r="21" strokeWidth="3" />
      <circle r="17.8" strokeWidth=".65" />
    </g>
    <g stroke="currentColor" strokeLinecap="round">
      {Array.from({ length: 12 }, (_, i) => <path key={i} d={i % 3 ? 'M0 -16v1' : 'M0 -16v3'}
        transform={`rotate(${i * 30})`} strokeWidth={i % 3 ? 1 : 1.8} />)}
      <path d="M0 2V-9" strokeWidth="2.4" transform={`rotate(${(minutes % 720) / 2})`} />
      <path d="M0 3V-14" strokeWidth="1.3" transform={`rotate(${(minutes % 60) * 6})`} />
    </g>
    <circle r="2" fill="#fff0c6" />
  </svg>
}

export default function BrassCrisisWatch({ watch, clock, scene, quest }) {
  const [open, setOpen] = useState(false)
  const anchor = useRef(null)
  const panel = useRef(null)
  const id = useId()
  const minutes = watch?.elapsed_minutes ?? clock?.elapsed_minutes
  const deadlines = watch?.public_deadlines || []
  const risk = quest?.status !== 'completed' && quest?.failure_consequence
  const level = urgency(deadlines, scene?.tension, risk)

  // The illustrated stage clips its background. Position the panel in the viewport.
  useLayoutEffect(() => {
    if (!open || !panel.current) return
    const place = () => {
      const rect = anchor.current.getBoundingClientRect()
      const card = panel.current
      const left = Math.max(12, Math.min(rect.left, window.innerWidth - card.offsetWidth - 12))
      const below = rect.bottom + 8
      card.style.left = left + 'px'
      card.style.top = Math.max(8, below + card.offsetHeight + 8 <= window.innerHeight
        ? below : rect.top - card.offsetHeight - 8) + 'px'
    }
    const dismiss = e => {
      if (!anchor.current.contains(e.target) && !panel.current.contains(e.target)) setOpen(false)
    }
    const escape = e => {
      if (e.key === 'Escape') { setOpen(false); anchor.current.focus() }
    }
    place()
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    document.addEventListener('pointerdown', dismiss)
    document.addEventListener('keydown', escape)
    return () => {
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
      document.removeEventListener('pointerdown', dismiss)
      document.removeEventListener('keydown', escape)
    }
  }, [open, watch, risk])

  if (!Number.isFinite(minutes)) return null
  const rest = !watch ? '' : !watch.rest_allowed ? '危机禁休' : watch.can_sleep ? '可扎营' : '可休整，无法安睡'
  return <>
    <button type="button" ref={anchor} className="brass-watch" data-urgency={level} aria-expanded={open}
      aria-controls={open ? id : undefined} onClick={() => setOpen(!open)} title="黄铜危机怀表 · 查看公开期限">
      <Dial minutes={minutes + (watch?.subminute_rounds || 0) / 10} />
      <span><strong>第 {watch?.day_number ?? Math.floor(minutes / 1440) + 1} 日{watch && ' · ' + watch.phase_label}</strong>
        <span>历时 {Math.floor(minutes / 60)} 时 {minutes % 60} 分</span></span>
      {rest && <span className="brass-rest">{rest}</span>}
      {deadlines.length > 0 && <b>余 {deadlines[0].remaining_minutes} 分</b>}
      <span aria-hidden="true">{open ? '▴' : '▾'}</span>
    </button>
    {open && createPortal(<section ref={panel} id={id} className="brass-agenda" aria-label="公开危机倒计时">
      <strong>黄铜危机怀表</strong>
      {deadlines.length ? <ol>{deadlines.map(item => <li key={item.id} data-urgency={item.urgency}>
        <b>剩余 {item.remaining_minutes} 分钟</b><span>{item.description}</span>
      </li>)}</ol> : <p>暂无公开期限。</p>}
      {risk && <p>已知风险 · {risk}</p>}
    </section>, document.body)}
  </>
}
