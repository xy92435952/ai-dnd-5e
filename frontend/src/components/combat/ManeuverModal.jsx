/**
 * ManeuverModal — 战斗宗师战技选择弹窗。
 *
 * Props:
 *   diceType  - '1d6' | '1d8' | '1d10' | '1d12' 优越骰大小
 *   remaining - number 剩余优越骰次数
 *   onUse     - (maneuverId: string) => void
 *   onClose   - () => void
 */
import { MANEUVERS } from '../../data/combat'
import { useState } from 'react'

export default function ManeuverModal({ diceType, remaining, known, combat, playerId, selectedTarget, onUse, onClose }) {
  const [rallySelection, setRallySelection] = useState('')
  const allies = (combat?.turn_order || []).filter(entry => !entry.is_enemy && entry.character_id !== playerId
    && combat.entities?.[entry.character_id]?.hp_current > 0)
  const rallyTarget = [rallySelection, selectedTarget].find(id => allies.some(entry => entry.character_id === id)) || ''
  const hasDice = remaining > 0
  const available = MANEUVERS.filter(m => !known || known.includes(m.id))
  const unavailableReason = hasDice ? '' : '没有可用优越骰'
  const requiresAttackTarget = maneuver => maneuver.attackManeuver && !selectedTarget
  const handleUse = (maneuverId) => {
    if (!hasDice) return
    if (maneuverId === 'rally') {
      if (!rallyTarget || combat?.turn_states?.[playerId]?.bonus_action_used) return
      onUse(maneuverId, rallyTarget)
    } else onUse(maneuverId)
    onClose()
  }

  return (
    <div
      className="maneuver-modal-backdrop"
      onClick={onClose}
    >
      <section
        className="maneuver-modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="maneuver-modal-title"
        aria-describedby="maneuver-modal-meta"
        onClick={e => e.stopPropagation()}
      >
        <div className="maneuver-modal-head">
          <h2 id="maneuver-modal-title" className="maneuver-modal-title">战技选择</h2>
          <div id="maneuver-modal-meta" className="maneuver-modal-meta">
            优越骰: {diceType} × {remaining}
          </div>
        </div>
        {available.some(m => m.id === 'rally') && <label className="maneuver-modal-ally">
          振奋的同伴
          <select aria-label="振奋的同伴" value={rallyTarget} onChange={event => setRallySelection(event.target.value)}>
            <option value="">选择一名同伴</option>
            {allies.map(entry => <option key={entry.character_id} value={entry.character_id}>
              {combat.entities[entry.character_id].name || entry.name || entry.character_id}
            </option>)}
          </select>
          <span>附赠动作；同伴须能看见或听见你。本游戏简化：临时生命值不叠加，保留较高值，相同则保留原来源。</span>
        </label>}
        <div className="maneuver-modal-list" role="list" aria-label="可用战技">
          {!available.length && <p role="status">没有可在此处使用的已学战技。</p>}
          {available.map(m => (
            <div
              key={m.id}
              className="maneuver-modal-item"
              role="listitem"
              aria-label={`${m.name}：${m.desc}`}
            >
              <button
                type="button"
                className="maneuver-modal-action"
                disabled={!hasDice || m.triggerOnly || requiresAttackTarget(m) || (m.id === 'rally' && (!rallyTarget || combat?.turn_states?.[playerId]?.bonus_action_used))}
                title={unavailableReason || (requiresAttackTarget(m) ? '先选择攻击目标' : m.triggerOnly ? m.desc : m.id === 'rally' && !rallyTarget ? '先选择振奋的同伴' : m.name)}
                aria-disabled={!hasDice || m.triggerOnly || requiresAttackTarget(m) || (m.id === 'rally' && (!rallyTarget || combat?.turn_states?.[playerId]?.bonus_action_used))}
                aria-label={`发动战技 ${m.name}。${m.desc}`}
                onClick={() => handleUse(m.id)}
              >
                <span className="maneuver-modal-icon" aria-hidden="true">{m.icon}</span>
                <span className="maneuver-modal-copy">
                  <span className="maneuver-modal-name">{m.name}</span>
                  <span className="maneuver-modal-desc">{m.desc}</span>
                </span>
              </button>
            </div>
          ))}
        </div>
        {!hasDice && (
          <div className="maneuver-modal-status" role="status" aria-live="polite">
            {unavailableReason}，无法发动战技。
          </div>
        )}
        <button type="button" className="btn-fantasy maneuver-modal-cancel" onClick={onClose}>取消</button>
      </section>
    </div>
  )
}
