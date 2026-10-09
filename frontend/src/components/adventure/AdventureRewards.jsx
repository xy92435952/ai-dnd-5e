import { visibleLootItems } from '../../utils/lootPresentation'

export default function AdventureRewards({ session, actor, onOpenLoot, onOpenCharacter }) {
  const count = visibleLootItems(session?.game_state?.loot_pool).filter(item => item.status === 'available').length
  const cap = session?.game_state?.gameplay?.progression?.level_caps?.[actor?.id]
  const canGrow = actor && Number.isFinite(cap) && cap > actor.level
  if (!count && !canGrow) return null
  return <section className="adventure-rewards" aria-label="冒险收获">
    <div><strong>冒险收获</strong>
      <p>{count > 0 && `发现 ${count} 项报酬，领取或分配后才会入账。`}
        {canGrow && `${actor.name}已获得成长资格，可升至 ${cap} 级。`}</p>
    </div>
    <div className="adventure-rewards-actions">
      {count > 0 && <button className="btn-fantasy" onClick={onOpenLoot}>查看并分配报酬</button>}
      {canGrow && <button className="btn-fantasy" onClick={onOpenCharacter}>查看角色成长</button>}
    </div>
  </section>
}
