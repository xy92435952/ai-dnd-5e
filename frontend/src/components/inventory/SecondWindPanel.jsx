import { useSyncExternalStore } from 'react'
import { charactersApi } from '../../api/client'
import { buildConditionActionLockReason } from '../../utils/conditionRules'

const subscribe = callback => {
  window.addEventListener('character-command-change', callback)
  return () => window.removeEventListener('character-command-change', callback)
}

export default function SecondWindPanel({ character, busy, onUse }) {
  const pending = useSyncExternalStore(subscribe, () => charactersApi.pendingCommand?.(character.id) || null)
  if (!['Fighter', '战士'].includes(character.char_class)) return null
  const used = Boolean(character.class_resources?.second_wind_used)
  const full = character.hp_current >= (character.hp_max ?? character.derived?.hp_max)
  const reason = !character.session_id ? '进入战役后可使用。'
    : pending ? '上次角色操作尚未确认，请先确认结果。'
    : character.command_context?.combat_active ? '战斗中请在战斗技能栏使用，消耗一个附赠动作。'
    : (character.hp_current <= 0 || buildConditionActionLockReason(character.conditions, character.condition_durations)) ? '当前无法行动，不能使用活力恢复。'
    : used ? '本次已用完，完成短休或长休后恢复。'
    : full ? '生命值已满。' : ''
  return <section className="inventory-section" aria-label="战士活力恢复">
    <h3>活力恢复</h3>
    <p>恢复 1d10 + 战士等级（{character.level}）点生命。每次短休或长休之间可使用一次。</p>
    {reason && <p role="status">{reason}</p>}
    <button type="button" className="btn-gold" disabled={Boolean(busy || reason)} onClick={onUse}>
      {busy ? '正在确认恢复结果…' : '使用活力恢复'}
    </button>
  </section>
}
