import { fireBoltObject, fireBoltObjects } from '../../utils/fireBolt'

export default function FireBoltTargetPicker({ combat, creatureId, objectId, onChange, showReadyHint = true }) {
  const objects = fireBoltObjects(combat)
  const creature = combat?.entities?.[creatureId]
  const selected = fireBoltObject(combat, objectId)
  return <div className="spell-metamagic" aria-label="火焰射线物体选择">
    <label>火焰射线攻击目标
      <select aria-label="火焰射线攻击目标" value={objectId || ''} onChange={event => onChange(event.target.value)}>
        <option value="">{creature ? `当前生物：${creature.name || creatureId}` : '先在棋盘选择生物，或选择下方物体'}</option>
        {objectId && !selected && <option value={objectId}>原物体已不在当前列表，请重新选择</option>}
        {objects.map(object => <option key={object.id} value={object.id}>
          {object.name || '物体'} · HP {object.hp_current}/{object.hp_max}{object.burning ? ' · 已点燃' : ''}{object.state === 'spilled' ? ' · 已洒漏，可引燃' : object.hp_current <= 0 ? ' · 已损毁' : ''}
        </option>)}
      </select>
    </label>
    <small>{selected?.interactive_prop ? '火焰伤害可引爆油桶和洒漏的油渍。' : '命中未被穿戴或携带的可燃物体时点燃；后续燃烧按场景规则或主持裁定，未配置时不自动逐轮扣血或蔓延。'}</small>
    {showReadyHint && objectId && <small>准备施法仍由当前生物移动触发，释放时攻击所选物体；物体本身不是移动触发者。</small>}
  </div>
}
