import './HeldCastingItems.css'
import { castingItemLabels as labels, getHeldCastingItems } from '../../utils/heldCastingItems'

export default function HeldCastingItems({ character, disabled = false, actionCost = null, onChange, onHolySymbolChange, inCombat = false }) {
  const items = getHeldCastingItems(character)
  const shield = character?.equipment?.shield
  const attached = shield?.holy_symbol
  const combat = inCombat || character?.command_context?.combat_active
  const holy = items.filter(({ name }) => ['Holy Symbol', '圣徽'].includes(name))
  if (!items.length && !attached) return null
  return <details className="held-casting-items">
    <summary>施法用品与手持物品</summary>
    <p>普通法器须拿在手中。圣徽也可显眼佩戴或固定在盾牌上；佩戴圣徽仍须满足姿势成分。材料包需要空手取用。</p>
    {actionCost && <p>{actionCost === 'action' ? '免费交互已用完，本次整理需要一个动作。' : '本回合可免费拿出或收起一件物品。'}</p>}
    <div className="held-casting-items-actions">
      {items.map(({ item, index, name }) => <button type="button" className="btn-ghost" key={item.instance_id || `${index}:${name}`}
        disabled={disabled || (typeof item === 'object' && item.quantity != null && item.quantity < 1)}
        onClick={() => onChange({ item_name: name, item_category: 'gear', item_index: index,
          item_snapshot: item, held: !item.held })}>
        {item.held ? '收起' : '拿出'} {labels[name] || name}
      </button>)}
    </div>
    {onHolySymbolChange && holy.map(({ item, index, name }) => <div className="holy-symbol-controls" key={`holy:${item.instance_id || index}`}>
      <p>圣徽：{item.worn_visible ? '显眼佩戴' : item.held ? '手持' : '收在背包'}。整理需要空手；盾徽装配在战斗外进行。</p>
      <div className="held-casting-items-actions">
        <button type="button" className="btn-ghost" disabled={disabled}
          onClick={() => onHolySymbolChange({ source: 'gear', item_index: index, item_snapshot: item,
            placement: item.worn_visible ? 'stowed' : 'worn_visible' })}>
          {item.worn_visible ? '收起佩戴的圣徽' : `佩戴 ${labels[name]}`}
        </button>
        {shield && !attached && <button type="button" className="btn-ghost" disabled={disabled || combat}
          onClick={() => onHolySymbolChange({ source: 'gear', item_index: index, item_snapshot: item,
            shield_snapshot: shield, placement: 'shield' })}>固定圣徽到盾牌</button>}
      </div>
    </div>)}
    {attached && <div className="holy-symbol-controls">
      <p>盾牌圣徽 · {shield.equipped === false ? '盾牌未装备，不能用于施法' : '持盾的手可完成本职业法术的材料与姿势成分'}。没有材料成分的法术仍须空手或战争施法者。</p>
      {onHolySymbolChange && <button type="button" className="btn-ghost" disabled={disabled || combat}
        onClick={() => onHolySymbolChange({ source: 'shield', item_index: 0, item_snapshot: attached,
          shield_snapshot: shield, placement: 'stowed' })}>卸下盾牌圣徽</button>}
    </div>}
  </details>
}
