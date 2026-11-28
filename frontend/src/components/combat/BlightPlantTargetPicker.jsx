import { blightPlant } from '../../utils/blightPlants'

export default function BlightPlantTargetPicker({ combat, creatureId, plantId, onChange, showReadyHint = true }) {
  const creature = combat?.entities?.[creatureId]
  const selected = blightPlant(combat, plantId)
  return <div className="spell-metamagic" aria-label="枯萎术植物选择">
    <label>枯萎术受术目标
      <select aria-label="枯萎术受术目标" value={plantId || ''} onChange={event => onChange(event.target.value)}>
        <option value="">{creature ? `当前生物：${creature.name || creatureId}` : '先在棋盘选择生物，或选择下方植物'}</option>
        {plantId && !selected && <option value={plantId}>原植物已不在当前列表，请重新选择</option>}
        {(combat?.plants || []).map(plant => <option key={plant.id} value={plant.id}>
          {plant.name || '植物'}{Number.isFinite(plant.hp_current) ? ` · HP ${plant.hp_current}/${plant.hp_max}` : ''}{plant.withered ? ' · 已枯死' : ''}
        </option>)}
      </select>
    </label>
    <small>需要看见 30 尺内的目标。非魔法且非生物的植物无需豁免，直接枯死；魔法植物进行体质劣势豁免，并以最大坏死伤害结算。具体性质由服务器确认。</small>
    {showReadyHint && plantId && <small>准备施法仍由当前生物移动触发，释放时作用于所选植物；植物不是移动触发者。</small>}
  </div>
}
