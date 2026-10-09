import marks from '../data/tokenMarks.json'

export default function TokenMark({ kind, className = '' }) {
  const mark = marks[kind]
  if (!mark) return null
  return <svg className={`token-mark ${className}`} data-mark={kind} viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={mark.path} /></svg>
}
