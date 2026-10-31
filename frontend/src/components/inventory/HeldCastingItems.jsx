import './HeldCastingItems.css'
import { castingItemLabels as labels, getHeldCastingItems } from '../../utils/heldCastingItems'

export default function HeldCastingItems({ character, disabled = false, actionCost = null, onChange }) {
  const items = getHeldCastingItems(character)
  if (!items.length) return null
  return <details className="held-casting-items">
    <summary>施法用品与手持物品</summary>
    <p>使用法器需要先拿在手中。材料包可用空手取用；收起武器也能腾出手。</p>
    {actionCost && <p>{actionCost === 'action' ? '免费交互已用完，本次整理需要一个动作。' : '本回合可免费拿出或收起一件物品。'}</p>}
    <div className="held-casting-items-actions">
      {items.map(({ item, index, name }) => <button type="button" className="btn-ghost" key={item.instance_id || `${index}:${name}`}
        disabled={disabled || (typeof item === 'object' && item.quantity != null && item.quantity < 1)}
        onClick={() => onChange({ item_name: name, item_category: 'gear', item_index: index,
          item_snapshot: item, held: !item.held })}>
        {item.held ? '收起' : '拿出'} {labels[name] || name}
      </button>)}
    </div>
  </details>
}
