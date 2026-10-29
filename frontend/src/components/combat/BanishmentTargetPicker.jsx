import { isBanished } from '../../utils/banishment'

export default function BanishmentTargetPicker({ combat, ids, level, onChange }) {
  const maximum = Math.max(1, level - 3)
  return <fieldset className="banishment-target-picker">
    <legend>放逐目标 · 已选 {ids.length} / {maximum}</legend>
    <div className="banishment-target-options">
    {Object.entries(combat?.entities || {}).filter(([id, entity]) =>
      combat?.entity_positions?.[id] && !isBanished(entity) && !entity.conditions?.includes('dead'))
      .map(([id, entity]) => <label key={id}>
        <input type="checkbox" checked={ids.includes(id)} disabled={!ids.includes(id) && ids.length >= maximum}
          onChange={() => onChange(ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id])} />
        <span>{entity.name || id}{entity.is_enemy ? ' · 敌方' : ' · 友方'}</span>
      </label>)}
    </div>
    <p>魅力豁免失败则暂时离场。需要专注；4 环一个目标，每升一环可多选一个。每个目标都须在 60 尺内且可见。</p>
    <small>旧角色未填写原生位面时按当前位面原生处理；十轮按先攻回合计时，延迟回合会影响计时锚点。</small>
  </fieldset>
}
