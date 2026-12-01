import { formatConditionLabel } from '../../utils/conditionRules'
import { formatRestElapsed } from '../../utils/restAvailability'

export default function AdventureRestResult({ result, onClose }) {
  if (!result || result.status === 'awaiting_consent') return null
  const title = result.kind === 'hit_die' ? '生命骰结算' : result.status === 'cancelled' ? '休息提议已取消' : result.interrupted ? '休息被打断'
    : `${result.rest_type === 'short' ? '短休' : '长休'}完成`
  const elapsed = formatRestElapsed(result)
  return <section className={`adventure-rest-result ${result.interrupted ? 'interrupted' : ''}`} role="status" aria-label="休息结果">
    <div><strong>{title}</strong>
      {elapsed && <span> · 经过 {elapsed}</span>}
      {result.interrupted && <p>{result.interruption_reason || '环境已改变，无法继续休息。'} 本次未获得恢复。</p>}
      {result.characters?.map(member => <p key={member.character_id || member.name}>{member.name}：HP {member.hp_current}/{member.hp_max}
        {member.hit_dice_spent > 0 ? ` · 消耗 ${member.hit_dice_spent} 颗生命骰` : ' · 未消耗生命骰'}
        {member.hit_die_rolls?.length > 0 && ` · 掷骰 ${member.hit_die_rolls.join('、')}`}
        {member.hit_dice_remaining != null && ` · 剩余生命骰 ${member.hit_dice_remaining}/${member.hit_dice_total ?? '?'}`}
        {member.conditions_removed?.length > 0 && ` · 解除 ${member.conditions_removed.map(formatConditionLabel).join('、')}`}
        {member.ineligible_reason ? ` · ${member.ineligible_reason}` : ''}
        {member.weapon_bond && <span> · {member.weapon_bond.status === 'completed' ? '武器绑定已完成' : '武器绑定未完成'}：{member.weapon_bond.name}</span>}
        {member.pact_tome_replacement && <span> · {member.pact_tome_replacement.status === 'completed' ? '影之书已重造，旧书已销毁' : '影之书重造未完成'}</span>}</p>)}
    </div><button className="btn-ghost" onClick={onClose} aria-label="收起休息结果">收起</button>
  </section>
}
