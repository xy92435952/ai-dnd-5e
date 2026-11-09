import { isBanished } from '../../utils/banishment'
import { isCombatEntityDead } from '../../utils/combat'

export default function AcidSplashTargetPicker({ combat, ids, onChange }) {
  return <fieldset className="spell-target-picker">
    <legend>酸液目标 · 已选 {ids.length} / 2</legend>
    <div className="spell-target-options">
      {Object.entries(combat?.entities || {}).filter(([id, entity]) =>
        combat?.entity_positions?.[id] && !isBanished(entity) && !isCombatEntityDead(entity))
        .map(([id, entity]) => <label key={id}>
          <input type="checkbox" checked={ids.includes(id)} disabled={!ids.includes(id) && ids.length >= 2}
            onChange={() => onChange(ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id])} />
          <span>{entity.name || id}{entity.is_enemy ? ' · 敌方' : ' · 友方'}</span>
        </label>)}
    </div>
    <p>选择一到两个可见生物，每个都在 60 尺内；两个目标须彼此相距不超过 5 尺。</p>
  </fieldset>
}
