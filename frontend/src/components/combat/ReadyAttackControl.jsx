import { useState } from 'react'

export default function ReadyAttackControl({ actor, disabled, isRanged, onReady, ready }) {
  const [precision, setPrecision] = useState(false)
  const [lunging, setLunging] = useState(false)
  const resources = actor?.class_resources || {}
  const known = resources.maneuvers_known || resources.maneuvers || []
  const hasPrecision = Array.isArray(known) && known.includes('precision')
  const canUsePrecision = hasPrecision && resources.superiority_dice_remaining > 0
  const hasLunging = Array.isArray(known) && known.includes('lunging')
  const canUseLunging = hasLunging && !isRanged && resources.superiority_dice_remaining > 0
  if (ready?.action_type === 'attack') return <div className="ready-attack-control" role="status">
    <strong>已准备攻击：{ready.target_name || '选定目标'}</strong>
    <small>{ready.attack_maneuver === 'lunging' ? '仅在自己回合触发时使用突刺；其他回合按普通触及攻击。'
      : ready.attack_maneuver === 'precision' ? '触发时使用精准；优势骰耗尽则普通攻击。' : '触发时进行普通攻击。'}
      {' '}等待目标移动；需要保留反应。</small>
  </div>
  return <div className="ready-attack-control" aria-label="准备攻击">
    <button type="button" disabled={disabled}
      title="消耗动作；选定目标移动且位于武器范围内时，使用反应攻击一次"
      onClick={() => onReady({ isRanged, precision: precision && canUsePrecision,
        ...(lunging && canUseLunging ? { attackManeuver: 'lunging' } : {}) })}>准备攻击</button>
    {hasPrecision && <label title="攻击前使用精准攻击；触发时才扣优势骰，届时耗尽则普通攻击">
      <input type="checkbox" checked={precision && canUsePrecision} disabled={disabled || !canUsePrecision}
        onChange={event => { setPrecision(event.target.checked); setLunging(false) }} />预用精准
    </label>}
    {hasLunging && <label title="仅在自己的回合触发时使用突刺；增加本次近战触及5尺，命中加优势骰伤害">
      <input type="checkbox" checked={lunging && canUseLunging} disabled={disabled || !canUseLunging}
        onChange={event => { setLunging(event.target.checked); setPrecision(false) }} />预用突刺
    </label>}
    <small>消耗动作准备；目标移动且位于武器范围时，使用反应攻击一次。</small>
  </div>
}
