import React, { useState } from 'react'
import { getAttackWeaponOptions } from '../../utils/combatWeapons'
import { getEndOfTurnRepeatSaveConditions } from '../../utils/conditionRules'
import { getLuckyPointsRemaining } from '../../utils/lucky'
import { getBardicInspiration } from '../../utils/bardicInspiration'

function getTurnControlReason({ isProcessing, isPlayerTurn, syncBlocked }) {
  if (syncBlocked) return '等待战斗同步恢复'
  if (isProcessing) return '正在结算上一项动作'
  if (!isPlayerTurn) return '等待你的回合'
  return ''
}

function getDelaySpentReason(turnState = {}) {
  if (!turnState) return ''
  if (turnState.action_used || turnState.actions_completed || turnState.action_surge_used_this_turn) return '已花费本回合动作，不能延迟'
  if (turnState.bonus_action_used) return '已花费本回合附赠动作，不能延迟'
  if (turnState.object_interaction_used) return '已使用本回合物品交互，不能延迟'
  if (Number(turnState.movement_used || 0) > 0) return '已移动，不能延迟'
  if (Number(turnState.attacks_made || 0) > 0) return '已攻击，不能延迟'
  return ''
}

export default function CombatHudControls({
  isProcessing,
  isPlayerTurn,
  canDelayTurn = isPlayerTurn,
  syncBlocked = false,
  moveMode,
  isRanged,
  selectedWeaponName = '',
  classResources = {},
  useLuckyAttack = false,
  useBardicAttack = false,
  useBardicEndSave = false,
  character,
  turnState,
  onEndTurn,
  onDelayTurn = () => {},
  delayTurnOptions = [],
  delayAfterEntityId = '',
  onDelayAfterEntityChange = () => {},
  onToggleMove,
  onToggleRanged,
  onSelectedWeaponChange,
  onToggleLuckyAttack,
  onToggleBardicAttack,
  onToggleBardicEndSave,
  onOpenManeuver,
  onOpenCharacter,
  onReturnAdventure,
  onForceEndCombat,
}) {
  const [endConfirm, setEndConfirm] = useState(false)
  const unused = turnState ? [!turnState.action_used && '动作', !turnState.bonus_action_used && '附赠动作'].filter(Boolean) : []
  const disabledReason = getTurnControlReason({ isProcessing, isPlayerTurn, syncBlocked })
  const delaySpentReason = canDelayTurn ? getDelaySpentReason(turnState) : ''
  const delayDisabledReason = getTurnControlReason({ isProcessing, isPlayerTurn: canDelayTurn, syncBlocked }) || delaySpentReason
  const actionDisabled = Boolean(disabledReason)
  const delayDisabled = Boolean(delayDisabledReason)
  const maneuverDisabledReason = disabledReason || (turnState?.bonus_action_used ? '已使用附赠动作' : '')
  const weaponOptions = getAttackWeaponOptions(character, isRanged)
  const luckyRemaining = getLuckyPointsRemaining(classResources)
  const canToggleLuckyAttack = luckyRemaining > 0 && !actionDisabled && typeof onToggleLuckyAttack === 'function'
  const bardic = getBardicInspiration(classResources)
  const canToggleBardicAttack = Boolean(bardic) && !actionDisabled && typeof onToggleBardicAttack === 'function'
  const repeatSaves = getEndOfTurnRepeatSaveConditions(
    character?.conditions || [],
    character?.condition_durations || {},
  )
  const canToggleBardicEndSave = Boolean(bardic) && repeatSaves.length > 0 && !actionDisabled && typeof onToggleBardicEndSave === 'function'
  const repeatSaveLabel = repeatSaves.map(save => {
    const dc = save.dc != null ? ` DC${save.dc}` : ''
    return `${save.label}${save.ability ? ` ${save.ability.toUpperCase()}` : ''}${dc}`
  }).join(' / ')
  const hasDelayTargets = delayTurnOptions.length > 0
  const delayTitle = hasDelayTargets
    ? '按所选位置延迟当前回合'
    : '将当前回合延迟到本轮末尾'
  const statusNotice = disabledReason || delaySpentReason

  return (
    <section className="combat-turn-controls" aria-label="战斗回合控制">
      <button
        className="end-turn-mega"
        onClick={() => { if (unused.length) setEndConfirm(true); else onEndTurn() }}
        disabled={actionDisabled}
        title={disabledReason || '结束当前回合'}
      >{syncBlocked ? '☰ 同步中' : '☰ 结束回合'}</button>

      {endConfirm && !actionDisabled && <div className="combat-end-reminder" role="group" aria-label="结束回合确认">
        <p>还有{unused.join('、') || '未消耗的资源'}。确定结束当前回合？</p>
        <button type="button" className="btn-gold" onClick={() => { setEndConfirm(false); onEndTurn() }}>确认结束回合</button>
        <button type="button" className="btn-ghost" onClick={() => setEndConfirm(false)}>继续行动</button>
      </div>}
      <div className="combat-turn-action-grid" role="group" aria-label="战斗行动命令">
        <button className="btn-ghost combat-turn-compact-action"
          onClick={() => onDelayTurn(delayAfterEntityId || null)}
          disabled={delayDisabled}
          title={delayDisabledReason || delayTitle}>
          延迟
        </button>
        {hasDelayTargets && (
          <select
            aria-label="延迟位置"
            value={delayAfterEntityId || ''}
            onChange={(event) => onDelayAfterEntityChange?.(event.target.value)}
            disabled={delayDisabled}
            title={delayDisabledReason || '选择延迟到哪个战斗者之后'}
            className="combat-turn-select"
          >
            <option value="">本轮末尾</option>
            {delayTurnOptions.map(option => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        )}
        <button className="btn-ghost combat-turn-compact-action"
          onClick={onToggleMove}
          disabled={actionDisabled}
          title={disabledReason || '切换移动模式'}>
          {moveMode ? '✓ 移动' : '► 移动'}
        </button>
        <button className="btn-ghost combat-turn-compact-action"
          onClick={onToggleRanged}
          disabled={actionDisabled}
          title={disabledReason || '切换远程攻击'}>
          {isRanged ? '✓ 远程' : '⊙ 远程'}
        </button>
        {onOpenManeuver && (
          <button type="button" className="btn-ghost combat-turn-compact-action"
            onClick={onOpenManeuver} disabled={Boolean(maneuverDisabledReason)}
            title={maneuverDisabledReason || '选择战技'}>
            战技
          </button>
        )}
        {luckyRemaining > 0 && (
          <button
            className={`${useLuckyAttack ? 'btn-gold' : 'btn-ghost'} combat-turn-compact-action`}
            onClick={onToggleLuckyAttack}
            disabled={!canToggleLuckyAttack}
            aria-pressed={Boolean(useLuckyAttack)}
            title={disabledReason || `剩余幸运点：${luckyRemaining}`}
          >
            幸运 {useLuckyAttack ? '启用' : '关闭'} · {luckyRemaining}
          </button>
        )}
        {bardic && (
          <button
            className={`${useBardicAttack ? 'btn-gold' : 'btn-ghost'} combat-turn-compact-action`}
            onClick={onToggleBardicAttack}
            disabled={!canToggleBardicAttack}
            aria-pressed={Boolean(useBardicAttack)}
            title={disabledReason || `诗人激励 ${bardic.die}`}
          >
            诗人激励 {useBardicAttack ? '启用' : '关闭'} · {bardic.die}
          </button>
        )}
        {bardic && repeatSaves.length > 0 && (
          <button
            className={`${useBardicEndSave ? 'btn-gold' : 'btn-ghost'} combat-turn-compact-action`}
            onClick={onToggleBardicEndSave}
            disabled={!canToggleBardicEndSave}
            aria-pressed={Boolean(useBardicEndSave)}
            title={disabledReason || `回合末豁免使用诗人激励 ${bardic.die}：${repeatSaveLabel}`}
          >
            回合末豁免 {useBardicEndSave ? '启用' : '关闭'} · {bardic.die}
          </button>
        )}
        <select
          aria-label="攻击武器"
          value={selectedWeaponName}
          onChange={(event) => onSelectedWeaponChange?.(event.target.value)}
          disabled={actionDisabled || (isRanged && weaponOptions.length === 0 && !selectedWeaponName)}
          title={disabledReason || '选择本次普通攻击使用的武器'}
          className="combat-turn-select combat-turn-weapon-select"
        >
          <option value="">{weaponOptions.length ? '自动选择手持武器' : isRanged ? '请先拿出远程武器' : '徒手攻击（1＋力量）'}</option>
          {selectedWeaponName && !weaponOptions.some(weapon => weapon.name === selectedWeaponName) &&
            <option value={selectedWeaponName} disabled>{selectedWeaponName}（已不在手中或无法使用）</option>}
          {weaponOptions.map(weapon => {
            const suffix = weapon.ammo != null
              ? ` · 弹药 ${weapon.ammo}`
              : weapon.count > 1
                ? ` ×${weapon.count}`
                : ''
            return (
              <option key={weapon.name} value={weapon.name}>
                {weapon.label}{suffix}
              </option>
            )
          })}
        </select>
        <button className="btn-ghost combat-turn-compact-action"
          onClick={onOpenCharacter}>
          角色卡
        </button>
        <button className="btn-ghost combat-turn-compact-action"
          onClick={onReturnAdventure}>
          ⏎ 返回
        </button>
        <button className="btn-danger combat-turn-compact-action combat-turn-danger-action"
          onClick={onForceEndCombat}>
          终止
        </button>
      </div>
      <details className="combat-rule-note"><summary>自订规则：延迟回合</summary><p>尚未移动、攻击或消耗动作／附赠动作时，可将当前回合移至所选单位之后或本轮末尾。这是本项目自订规则。</p></details>
      {statusNotice && (
        <div className="combat-turn-status" role="status" aria-live="polite">
          {statusNotice}
        </div>
      )}
    </section>
  )
}
