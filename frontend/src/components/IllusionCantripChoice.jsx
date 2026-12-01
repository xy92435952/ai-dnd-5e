import './RacialCantripChoice.css'

export default function IllusionCantripChoice({ plan, onChange, disabled }) {
  if (!plan?.active || plan.learned) return null
  return <fieldset className="racial-cantrip-choice" disabled={disabled}>
    <legend>精通次级幻影</legend>
    {plan.error ? <p role="alert">{plan.error}</p> : plan.needsChoice
      ? <label>额外法师戏法
        <select value={plan.selected} onChange={event => onChange(event.target.value)}>
          <option value="">选择尚未学会的法师戏法</option>
          {plan.choices.map(name => <option key={name} value={name}>{name}</option>)}
        </select>
      </label>
      : <p>自动习得次级幻象。</p>}
    <p>使用智力，不占普通职业戏法名额。</p>
  </fieldset>
}
