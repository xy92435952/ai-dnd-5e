import { unrestrictedSelection } from '../utils/thirdCaster'

export default function ThirdCasterSpellChoices({ plan, spells = [], details = [], value = [], onChange }) {
  if (!plan) return null
  const selection = unrestrictedSelection(plan, spells, details, value)
  return <fieldset className="create-field">
    <legend>奥术学习名额</legend>
    <p className="hint">常规名额：{plan.schools.join(' / ')}。本次不限学派名额：{plan.unrestrictedCount}。
      下列预设可调整；升级替换这些法术时仍可选择其他学派。</p>
    {selection.names.map((name, index) => <label className="lbl" key={index}>
      不限学派名额 {index + 1}
      <select className="input-fantasy" aria-label={`不限学派名额 ${index + 1}`} value={name}
        onChange={event => onChange(selection.names.map((item, slot) => slot === index ? event.target.value : item))}>
        {spells.map(spell => <option key={spell} value={spell}
          disabled={spell !== name && selection.names.includes(spell)}>{spell}</option>)}
      </select>
    </label>)}
    {plan.required_cantrip && <p className="hint">戏法须包含：{plan.required_cantrip}</p>}
    {selection.error && <p role="alert">{selection.error}</p>}
  </fieldset>
}
