import './RuleSupportNote.css'

export default function RuleSupportNote({ support, expanded = false }) {
  if (!support) return null
  const explanation = [support.summary, ...(support.limitations || [])].filter(Boolean).join(' ')
  return (
    <span className="rule-support-note" data-support={support.status} title={explanation}>
      <strong>{support.label}</strong>
      {expanded && <span>{explanation}</span>}
    </span>
  )
}
