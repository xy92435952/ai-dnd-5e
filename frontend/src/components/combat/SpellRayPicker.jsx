export default function SpellRayPicker({ id, targets, combat, onChange, bonus, mode = 'planned', onModeChange, paid = false }) {
  return <fieldset id={id} className="spell-ray-picker">
    <legend>{targets.length} 束灼热射线 · 按顺序结算</legend>
    <p>每束独立攻击，命中造成 2d6 火焰伤害。{paid ? '用一个动作完成施法。'
      : `整次施法消耗一个法术位和一个${bonus ? '附赠' : ''}动作。`}</p>
    {!paid && <label>射线目标方式 <select aria-label="射线目标方式" value={mode} onChange={event => onModeChange?.(event.target.value)}>
      <option value="sequential">逐束选择：看完结果再选下一目标</option>
      <option value="planned">预先分配全部目标</option>
    </select></label>}
    <p>{mode === 'sequential' ? '先选择第一束目标，之后每束结算完再选择下一目标。' : '施放前确定全部目标；后续射线仍射向原定目标。'}选择友方也会造成伤害。</p>
    {(mode === 'sequential' ? targets.slice(0, 1) : targets).map((target, index) => <label key={index}>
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
