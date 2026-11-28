export default function SpellMissilePicker({ id, targets, combat, onChange, bonus, paid = false }) {
  return <fieldset id={id} className="spell-ray-picker">
    <legend>{targets.length} 枚魔法飞弹 · 同时命中</legend>
    <p>选择 120 尺内可见的生物，可集中或分配目标。{paid ? '用一个动作完成施法。'
      : `消耗一个法术位和一个${bonus ? '附赠' : ''}动作。`}</p>
    <p>本项目裁定：共掷一次 1d4+1，每枚造成该数值的力场伤害；每枚分别计算专注与濒死伤害事件。护盾术可挡住指向该目标的全部飞弹。</p>
    {targets.map((target, index) => <label key={index}>
      第 {index + 1} 枚
      <select aria-label={`第 ${index + 1} 枚飞弹目标`} value={target} onChange={event => onChange(index, event.target.value)}>
        <option value="">选择目标</option>
        {Object.entries(combat?.entities || {}).map(([key, entity]) => <option key={key} value={key}>
          {entity.name || key}{entity.is_enemy ? '' : '（友方）'}
        </option>)}
      </select>
    </label>)}
  </fieldset>
}
