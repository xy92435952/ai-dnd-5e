import { useState } from 'react'
import { banishmentLabel, banishmentStatus, isBanished } from '../../utils/banishment'

export default function ReadyAttackControl({ actor, disabled, isRanged, onReady, onReadyMove, ready, combat, actorId, selectedTarget }) {
  const [precision, setPrecision] = useState(false)
  const [lunging, setLunging] = useState(false)
  const [readyTarget, setReadyTarget] = useState(null)
  const targets = Object.entries(combat?.entities || {}).filter(([id, entity]) => {
    const status = banishmentStatus(entity)?.status
    return id !== actorId && entity.hp_current !== 0 && !entity.dead && !entity.conditions?.includes('dead')
      && status !== 'departed' && (combat?.entity_positions?.[id] || ['active', 'return_pending'].includes(status))
  })
  const targetId = readyTarget ?? selectedTarget ?? ''
  const validTarget = targets.some(([id]) => id === targetId)
  const blocked = disabled || Boolean(combat && !validTarget)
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
    {combat && <label>准备攻击目标
      <select aria-label="准备攻击目标" value={validTarget ? targetId : ''} disabled={disabled}
        onChange={event => setReadyTarget(event.target.value)}>
        <option value="">选择触发目标</option>
        {targets.map(([id, entity]) => <option key={id} value={id}>
          {entity.name || '已知生物'}{isBanished(entity) ? ` · ${banishmentLabel(entity)}` : ''}
        </option>)}
      </select>
    </label>}
    <button type="button" disabled={blocked}
      title="消耗动作；选定目标移动且位于武器范围内时，使用反应攻击一次"
      onClick={() => onReady({ isRanged, precision: precision && canUsePrecision,
        ...(combat ? { targetId } : {}),
        ...(lunging && canUseLunging ? { attackManeuver: 'lunging' } : {}) })}>准备攻击</button>
    {onReadyMove && <button type="button" className="ready-move-desktop" disabled={blocked}
      title="先选触发目标，再选移动目的地"
      onClick={() => onReadyMove(targetId)}>准备移动</button>}
    {hasPrecision && <label title="攻击前使用精准攻击；触发时才扣优势骰，届时耗尽则普通攻击">
      <input type="checkbox" checked={precision && canUsePrecision} disabled={blocked || !canUsePrecision}
        onChange={event => { setPrecision(event.target.checked); setLunging(false) }} />预用精准
    </label>}
    {hasLunging && <label title="仅在自己的回合触发时使用突刺；增加本次近战触及5尺，命中加优势骰伤害">
      <input type="checkbox" checked={lunging && canUseLunging} disabled={blocked || !canUseLunging}
        onChange={event => { setLunging(event.target.checked); setPrecision(false) }} />预用突刺
    </label>}
    <small>消耗动作准备；目标移动且位于武器范围时，使用反应攻击一次。</small>
    {combat && validTarget && isBanished(combat.entities[targetId]) && <small>
      可以等待这个目标返场；届时仍需看见目标且在武器范围内。到你下个回合仍未触发，准备会失效。
    </small>}
  </div>
}
