export default function SpellRayPicker({ id, targets, combat, onChange, bonus }) {
  return <fieldset id={id} className="spell-ray-picker">
    <legend>{targets.length} 束灼热射线 · 按顺序结算</legend>
    <p>每束独立攻击，命中造成 2d6 火焰伤害。整次施法消耗一个法术位和一个{bonus ? '附赠' : ''}动作。</p>
    <p>施放前确定全部目标；后续射线仍射向原定目标。选择友方也会造成伤害。</p>
    {targets.map((target, index) => <label key={index}>
      第 {index + 1} 束
      <select aria-label={`第 ${index + 1} 束目标`} value={target} onChange={event => onChange(index, event.target.value)}>
        <option value="">选择目标</option>
        {Object.entries(combat?.entities || {}).map(([key, entity]) => <option key={key} value={key}>
          {entity.name || key}{entity.is_enemy ? '' : '（友方）'}
        </option>)}
      </select>
    </label>)}
  </fieldset>
}
