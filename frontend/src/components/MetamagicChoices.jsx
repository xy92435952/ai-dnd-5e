import './MetamagicChoices.css'

export default function MetamagicChoices({ plan, options, onChange, disabled = false }) {
  if (!plan?.capacity) return null
  return <fieldset className="metamagic-choices" disabled={disabled}>
    <legend>已学超魔（{plan.selected.length}/{plan.capacity}）</legend>
    <p>3级选择两项，10级和17级各增加一项。已学选项保留；学习记录不代表所有施法效果已实现。</p>
    <div className="metamagic-choice-grid">
      {Object.entries(options || {}).map(([id, option]) => <label key={id}>
        <input type="checkbox" aria-label={`学习超魔 ${option.label}`} checked={plan.selected.includes(id)}
          disabled={plan.known.includes(id) || !plan.selected.includes(id) && plan.selected.length >= plan.capacity}
          onChange={() => onChange(plan.selected.includes(id) ? plan.selected.filter(value => value !== id) : [...plan.selected, id])} />
        <span><strong>{option.label}{plan.known.includes(id) ? ' · 已学' : ''}</strong><small>{option.support}</small></span>
      </label>)}
    </div>
    {!plan.valid && <p role="status">请选满 {plan.capacity} 项不同超魔。</p>}
  </fieldset>
}
