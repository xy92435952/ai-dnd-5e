/**
 * RestModal — 休息选择弹窗（长休 / 短休）。
 *
 * Props:
 *   party   - 当前队伍角色，用于确认前预览休息影响
 *   onRest  - (rest_type: 'long' | 'short') => void
 *   onClose - () => void
 */
import Overlay from './Overlay'
import { RestIcon } from '../Icons'
import { summarizeRestPreview } from '../../utils/restPreview'
import { useState } from 'react'
import { getRestAvailability } from '../../utils/restAvailability'
import { sceneAbsenceLabel, isSceneAbsent } from '../../utils/scenePresence'

function RestOption({ type, title, subtitle, summary, selected, onSelect }) {
  return (
    <button
      className={`btn-fantasy rest-option ${selected ? 'selected' : ''}`}
      aria-pressed={selected}
      aria-label={`选择${title}`}
      onClick={() => onSelect(type)}
    >
      <div className="rest-option-main">
        <strong>{title}</strong>
        <span>{subtitle}</span>
      </div>
      <div className="rest-option-stats" aria-label={`${title}预览摘要`}>
        <span>{summary.wounded} 人回血</span>
        <span>{summary.slotUsers} 人回法术位</span>
        {type === 'long' ? (
          <span>已知到期状态 {summary.conditions} 个</span>
        ) : (
          <span>{summary.hitDiceRisk} 人生命骰不足</span>
        )}
      </div>
    </button>
  )
}

function PartyRestPreview({ preview, availability }) {
  if (preview.length === 0) {
    return <p className="rest-empty">当前队伍没有可预览的角色状态。</p>
  }

  return (
    <div className="rest-party-preview" aria-label="休息前队伍状态预览">
      {preview.map(member => {
        const hpPct = member.hpMax ? Math.max(0, Math.min(100, (member.hpCurrent / member.hpMax) * 100)) : 0
        const reason = availability.members.find(item => item.id === member.id)?.reason || availability.blockedReason
        return (
          <section className="rest-member" key={member.id || member.name}>
            <div className="rest-member-head">
              <strong>{member.name}</strong>
              <span>HP {member.hpCurrent}/{member.hpMax || '?'}</span>
            </div>
            <div className="rest-member-meter" aria-hidden="true">
              <span className="rest-member-meter-fill" style={{ '--rest-member-hp-width': `${hpPct}%` }} />
            </div>
            <div className="rest-member-meta">
              {member.hitDiceRemaining != null && member.hitDiceTotal != null && (
                <span>生命骰 {member.hitDiceRemaining}/{member.hitDiceTotal}</span>
              )}
              {member.slotRestores.length > 0 && <span>法术位 {member.slotRestores.join('/')}</span>}
              {member.conditionChanges.length > 0 && <span>状态 {member.conditionChanges.join('/')}</span>}
            </div>
            <ul>
              {reason ? <li>本次不会获得恢复：{reason}</li> : member.effects.map(effect => <li key={effect}>{effect}</li>)}
            </ul>
          </section>
        )
      })}
    </div>
  )
}

export default function RestModal({ party = [], worldState, myUserId, controlledIds, pendingRest, hitDiceWindow, onSpendHitDie, disabled, onRest, onClose }) {
  const [selectedRestType, setSelectedRestType] = useState(pendingRest?.rest_type || (hitDiceWindow ? 'short' : 'long'))
  const [hitDice, setHitDice] = useState({})
  const presentParty = party.filter(member => !isSceneAbsent(member))
  const absentParty = party.filter(isSceneAbsent)
  const longSummary = summarizeRestPreview(presentParty, 'long')
  const shortSummary = summarizeRestPreview(presentParty, 'short')
  const selectedSummary = selectedRestType === 'long' ? longSummary : shortSummary
  const selectedLabel = selectedRestType === 'long' ? '长休' : '短休'
  const availability = getRestAvailability(presentParty, worldState, selectedRestType)
  const noParticipants = presentParty.length === 0 && absentParty.length > 0
  const alreadyAgreed = Boolean(myUserId && pendingRest?.accepted_user_ids?.includes(myUserId))

  return (
    <Overlay onClose={onClose}>
      <div className="rest-modal-head">
        <h3>
          <RestIcon size={18} color="var(--amber)" /> 休息
        </h3>
        <button type="button" onClick={onClose} aria-label="关闭休息面板">×</button>
      </div>
      <p className="rest-explainer">
        短休经过 1 小时，长休经过 8 小时。多人需要各角色控制者确认，世界事件可能打断休息。下面是确认前预览，最终恢复以完成时的角色状态为准。24 小时内只能获得一次长休收益，开始时须有至少 1 点生命值。
      </p>
      {selectedRestType === 'long' && <p role="note">长休结束时还会结束符合恢复条件队员的专注；关联状态是否解除，以完成后的结算为准。</p>}
      {pendingRest && <p role="note">队伍休息确认：{pendingRest.accepted_user_ids.length}/{pendingRest.required_user_ids.length} 人已同意。</p>}
      <div className="rest-selection-status" role="status" aria-live="polite">
        <span>当前选择</span>
        <strong>{selectedLabel}</strong>
        <b>{selectedSummary.previews.length} 名角色预览</b>
      </div>
      <div className="rest-options">
        <RestOption
          type="long"
          title="长休（8小时）"
          subtitle="恢复 HP、法术位和部分生命骰；持续状态按各自期限处理"
          summary={longSummary}
          selected={selectedRestType === 'long'}
          onSelect={type => { if (!pendingRest) setSelectedRestType(type) }}
        />
        <RestOption
          type="short"
          title="短休（1小时）"
          subtitle="可选择消耗生命骰，掷完后再决定是否继续；魔契者恢复法术位"
          summary={shortSummary}
          selected={selectedRestType === 'short'}
          onSelect={type => { if (!pendingRest) setSelectedRestType(type) }}
        />
      </div>
      <PartyRestPreview preview={selectedSummary.previews} availability={availability} />
      {absentParty.length > 0 && <section aria-label="未参与休息的队员">
        {absentParty.map(member => <p key={member.id}>{member.name}：{sceneAbsenceLabel(member)}，不参与本次休息，不会获得生命值与资源恢复；持续效果仍随时间经过。</p>)}
      </section>}
      {noParticipants && <p role="status">没有在场队员可以参与休息。</p>}
      {(availability.blockedReason || availability.members.length > 0 || availability.warning) && (
        <section className="rest-eligibility" aria-label="休息资格" aria-live="polite">
          {availability.blockedReason && <strong>{availability.blockedReason}</strong>}
          {availability.members.map(member => <p key={member.id}>{member.name}：{member.reason}</p>)}
          {!availability.blockedReason && availability.members.length > 0 && <p>其他符合条件的角色仍可休息；上列角色不会获得本次长休收益。</p>}
          {availability.warning && <p>{availability.warning}</p>}
        </section>
      )}
      {selectedRestType === 'short' && hitDiceWindow && <p role="note">这一小时短休已完成。可以逐颗消耗生命骰，继续行动后结束本次选择。</p>}
      {selectedRestType === 'short' && presentParty.filter(member => !controlledIds || controlledIds.includes(member.id)).map(member => hitDiceWindow ? (
        <button key={member.id} className="btn-fantasy" disabled={disabled || !(member.hit_dice_remaining ?? member.level) || member.hp_current >= (member.hp_max ?? member.derived?.hp_max)}
          onClick={() => onSpendHitDie(hitDiceWindow.rest_id, member.id)}>{member.name} 再消耗一颗生命骰</button>
      ) : (
        <label key={member.id} className="rest-member-meta">
          {member.name} 消耗生命骰
          <select aria-label={`${member.name} 消耗生命骰`} value={hitDice[member.id] || 0} disabled={disabled || alreadyAgreed}
            onChange={event => setHitDice(previous => ({ ...previous, [member.id]: Number(event.target.value) }))}>
            {Array.from({ length: (member.hit_dice_remaining ?? member.level ?? 0) + 1 }, (_, count) => (
              <option value={count} key={count}>{count} 颗</option>
            ))}
          </select>
        </label>
      ))}
      <div className="rest-modal-actions" role="group" aria-label="休息操作">
        {!(selectedRestType === 'short' && hitDiceWindow) && <button className="btn-fantasy" disabled={disabled || noParticipants || Boolean(availability.blockedReason) || alreadyAgreed} onClick={() => onRest(selectedRestType, {
          ...(pendingRest ? { proposal_id: pendingRest.id } : {}),
          ...(selectedRestType === 'short' ? { hit_dice: Object.fromEntries(Object.entries(hitDice).filter(([id]) => presentParty.some(member => member.id === id))) } : {}),
        })} aria-label={`执行${selectedLabel}`}>
          {alreadyAgreed ? '已同意，等待队友' : `${pendingRest ? '同意' : '执行'}${selectedLabel}`}
        </button>}
        {pendingRest && <button className="btn-fantasy secondary" disabled={disabled} onClick={() => onRest(pendingRest.rest_type, { proposal_id: pendingRest.id, decision: 'cancel' })}>取消队伍提议</button>}
        <button className="btn-fantasy secondary" onClick={onClose} aria-label="取消休息">{hitDiceWindow && selectedRestType === 'short' ? '完成，返回冒险' : '返回冒险'}</button>
      </div>
    </Overlay>
  )
}
