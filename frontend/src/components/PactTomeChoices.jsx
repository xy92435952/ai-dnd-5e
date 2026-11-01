import './RacialCantripChoice.css'

export default function PactTomeChoices({ plan, onChange, disabled }) {
  if (!plan?.active) return null
  return <div className="racial-cantrip-choice">
    <label>契约恩赐
      <select value={plan.selected === null ? '' : 'tome'} disabled={disabled}
        onChange={event => onChange(event.target.value ? ['', '', ''] : null)}>
        <option value="">暂不选择，可在角色卡继续</option>
        <option value="tome">书契 · 三个额外戏法</option>
      </select>
    </label>
    {plan.selected !== null && <>
      <p>从任意职业列表选择三个不同戏法，使用魅力，不占职业戏法名额。影之书在身边时才能使用。</p>
      {[0, 1, 2].map(index => <label key={index}>书契戏法 {index + 1}
        <select disabled={disabled} value={plan.selected[index] || ''} onChange={event => {
          const next = [...plan.selected]; next[index] = event.target.value; onChange(next)
        }}>
          <option value="">请选择戏法</option>
          {plan.options.map(name => <option key={name} value={name}
            disabled={plan.selected.some((choice, i) => i !== index && choice === name)}>{name}{plan.unavailable?.[name] ? '（暂不可自动结算）' : ''}</option>)}
        </select>
      </label>)}
      <p>只显示当前已收录的戏法；具体效果以法术说明为准。影之书不代替材料或法器，也不自动赋予仪式施法。</p>
      {plan.selected.filter(name => plan.unavailable?.[name]).map(name =>
        <p key={name} role="status">{name}：{plan.unavailable[name]}。仍可保存学习选择。</p>)}
    </>}
  </div>
}
