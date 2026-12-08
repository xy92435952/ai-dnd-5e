import { useState } from 'react'
import { PROP_STATE_LABELS, PROP_SYMBOLS } from '../../utils/combatSceneViewModel'

const triggerLabels = { brazier: '踢翻火盆', chandelier: '解开吊灯绳索', oil_barrel: '引爆油桶',
  barricade: '撞塌木掩体', alarm_bell: '敲响警钟' }
const directions = [['n', '北'], ['ne', '东北'], ['e', '东'], ['se', '东南'], ['s', '南'], ['sw', '西南'], ['w', '西'], ['nw', '西北']]
const breakdownLabels = { base: '基础', wisdom: '感知', challenge: '强度', injury: '伤势', pressure: '战况', resolve: '满血士气' }

function propAttackRangeHint({ prop, origin, gridData, isRanged, horizontalFt, attackRanges }) {
  if (!origin) return '角色当前不在战场上'
  const { melee_reach_ft: reach = 5, ranged_max_ft: rangedMax } = attackRanges || {}
  if (isRanged && !rangedMax) return '没有可用的远程武器'
  const tile = gridData?.[`${prop.x}_${prop.y}`]
  const targetHeight = prop.kind === 'chandelier' && !isRanged
    ? ([tile?.z, tile?.z_ft, tile?.elevation_ft, tile?.height_ft].find(Number.isFinite) ?? 0)
    : (prop.z_ft ?? 0)
  const distance = Math.max(horizontalFt, Math.abs((origin.z ?? 0) - targetHeight))
  if (isRanged) return distance > rangedMax ? `超出远程武器射程（最远 ${rangedMax} 尺）` : ''
  return distance > reach ? `超出近战触及范围（需 ${reach} 尺内），请先靠近或切换远程` : ''
}

export function CombatPropPanel({ prop, props, origin, gridData, attackRanges, isRanged, isBusy, canAct, onSelect, onClose, onSubmit }) {
  const [direction, setDirection] = useState('')
  const horizontalFt = origin ? 5 * Math.max(Math.abs(origin.x - prop.x), Math.abs(origin.y - prop.y)) : Infinity
  const attackHint = propAttackRangeHint({ prop, origin, gridData, isRanged, horizontalFt, attackRanges })
  const interactions = prop.available_interactions || []
  return <div className="target-card-wrap">
    <section className="target-card combat-prop-panel" aria-label={`环境物件 ${prop.label}`}>
      <div className="tactical-action-heading">
        <strong>{PROP_SYMBOLS[prop.kind]} {prop.label}</strong>
        <button type="button" onClick={onClose} aria-label="关闭环境物件">关闭</button>
      </div>
      {props.length > 1 && <select aria-label="选取战场物件" value={prop.id} onChange={event => onSelect(event.target.value)}>
        {props.map(item => <option key={item.id} value={item.id}>{item.label} · {PROP_STATE_LABELS[item.state]}</option>)}
      </select>}
      <small>{PROP_STATE_LABELS[prop.state]} · HP {prop.hp_current}/{prop.hp_max} · AC {prop.ac}</small>
      {['brazier', 'barricade'].includes(prop.kind) && interactions.includes('trigger') && <label>
        作用方向 <select aria-label="作用方向" value={direction} onChange={event => setDirection(event.target.value)}>
          <option value="">远离角色</option>
          {directions.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>}
      <div className="tactical-action-row">
        {interactions.map(interaction => {
          const attack = interaction === 'attack'
          const label = attack ? (isRanged ? `射击${prop.label}` : `攻击${prop.label}`)
            : interaction === 'sabotage' ? '禁用警钟' : triggerLabels[prop.kind]
          const rangeHint = attack ? attackHint : horizontalFt > 5 ? '需要相邻 5 尺' : ''
          return <button key={interaction} type="button" disabled={isBusy || !canAct || Boolean(rangeHint)}
            title={rangeHint || '消耗一个标准动作'}
            onClick={() => onSubmit({ prop_id: prop.id, interaction,
              ...(attack && isRanged ? { is_ranged: true } : {}),
              ...(!attack && direction ? { direction } : {}),
            })}>{label}</button>
        })}
      </div>
    </section>
  </div>
}

export function CombatParleyControls({ entity, canAct, isBusy, result, onSubmit }) {
  const available = entity?.is_enemy && entity.hp_current > 0 && entity.life_state !== 'surrendered' && !entity.banishment
  const dice = result?.target_id === entity?.id ? result.dice_result : null
  if (!available && !dice) return null
  return <div className="combat-parley-controls">
    {available && <details>
      <summary>劝降 · 消耗动作{entity.hp_current <= Math.floor(entity.hp_max / 2) ? ' · 重伤易劝降' : ''}</summary>
      <div className="tactical-action-row">
        <button type="button" disabled={isBusy || !canAct} onClick={() => onSubmit({ approach: 'intimidate', target_id: entity.id })}>威吓劝降</button>
        <button type="button" disabled={isBusy || !canAct} onClick={() => onSubmit({ approach: 'persuade', target_id: entity.id })}>说服停火</button>
      </div>
    </details>}
    {dice && <div role="status">
      <b>d20 {dice.d20} · 合计 {dice.total} / DC {dice.dc}</b>
      <small>{Object.entries(dice.dc_breakdown || {}).map(([key, value]) =>
        `${breakdownLabels[key] || key} ${value >= 0 ? '+' : ''}${value}`).join(' · ')}</small>
      <small>{result.narration}</small>
    </div>}
  </div>
}

export function CombatTacticalShortcuts({ isRanged, nonLethal, onToggleNonLethal, onOpenProps, onRecover }) {
  const label = isRanged ? '只有近战攻击可以宣告非致命击倒'
    : nonLethal ? '非致命：近战归零击晕活捉' : '启用近战非致命击倒'
  return <div className="tactical-action-row combat-tactical-shortcuts">
    <button type="button" disabled={isRanged} aria-pressed={nonLethal && !isRanged} title={label}
      onClick={onToggleNonLethal}>{nonLethal && !isRanged ? '非致命：近战归零击晕活捉' : '非致命'}</button>
    {onOpenProps && <button type="button" onClick={onOpenProps}>环境物件</button>}
    {onRecover && <button type="button" onClick={onRecover}>取回环境／交涉结果</button>}
  </div>
}
