import { useId, useState } from 'react'
import ManeuverMovementPrompt from './ManeuverMovementPrompt'
import WeaponDicePrompt from './WeaponDicePrompt'
import ReadySpellReleaseChoice from './ReadySpellReleaseChoice'
import { damageOriginWarnings } from '../../utils/damageOrigin'
import { localizedDamageType } from '../../utils/combatHazards'
import {
  featherFallCastLabel,
  getReactionPromptContext,
  getReactionPromptMeta,
  isCounterspellCheck,
  isReactionPromptForCharacter,
  normalizeReactionOptions,
  spellReactionOptionKey,
} from '../../utils/combatReactionPrompt'

export default function ReactionPrompt({
  prompt,
  currentCharacterId = null,
  combat,
  onReact,
  onCancel,
  retryPending = false,
  busy = false,
  syncMessage = '',
  error,
}) {
  const promptDomId = useId()

  if (!prompt) return null

  const canReact = retryPending || isReactionPromptForCharacter(prompt, currentCharacterId)
  const options = normalizeReactionOptions(prompt)
  const groupedFall = Array.isArray(prompt.falling_targets)
  const fallOptions = groupedFall ? options.filter(option => option.type === 'feather_fall') : []
  const otherOptions = groupedFall ? options.filter(option => option.type !== 'feather_fall') : options
  const meta = getReactionPromptMeta(prompt)
  const context = getReactionPromptContext(prompt)
  const reactorLabel = prompt.reactor_name || prompt.reactor_character_name || prompt.reactor_character_id || '另一名角色'
  const titleId = `${promptDomId}-title`
  const contextId = `${promptDomId}-context`
  const statusId = `${promptDomId}-status`
  const choosingSave = prompt.trigger === 'failed_saving_throw'
    || prompt.trigger === 'spell_save'
    || prompt.trigger === 'maneuver_saving_throw'
    || prompt.trigger === 'reaction_saving_throw'
  const choosingManeuver = prompt.trigger === 'weapon_attack_roll'
  const closingAbsentManeuver = (choosingManeuver || choosingSave || ['reaction_spell', 'reaction_spell_unpaid', 'ray_spell', 'spell_hit', 'hazard'].includes(prompt.cancelled_action)
    || ['commanders_strike', 'melee_attack_missed'].includes(prompt.trigger))
    && (prompt.cancellation_reason === 'participant_absent'
      || (prompt.cancelled_action === 'concentration' && prompt.cancellation_reason === 'concentration_replaced'))
  const cancelledLabel = { spell_hit: '结束已取消的法术', ray_spell: '结束已取消的射线', hazard: '结束已取消的环境伤害', concentration: '结束已失效的专注豁免', reaction_spell: '结束已取消的地狱斥责', reaction_spell_unpaid: '结束已失效的斥责机会' }[prompt.cancelled_action] || '结束已取消的攻击'
  const cancelledContext = prompt.cancelled_action === 'ray_spell' ? '本束不造成伤害，原骰点、此前伤害与已付法术位保留，不消耗防御资源。'
    : prompt.cancelled_action === 'spell_hit' ? '本次法术不造成伤害，原骰点与已付施法资源保留，不消耗护盾术。'
    : prompt.cancelled_action === 'reaction_spell_unpaid' ? '此前伤害保留，斥责未发动，不消耗反应或法术位。'
    : prompt.cancelled_action === 'reaction_spell' ? '未结算的斥责伤害已取消，先前伤害与已付反应、法术位保留。'
    : prompt.cancelled_action === 'concentration' ? '旧专注等待已结束，先前伤害保留。'
    : prompt.cancelled_action === 'hazard' ? '本次环境伤害已取消，原骰点和已付成本保留。' : '攻击已取消，原骰点和已付成本保留。'
  const choosingCounterspellCheck = isCounterspellCheck(prompt.trigger)
  const counterspellCut = prompt.trigger === 'cutting_words_counterspell_check'
  const counterspellTitle = counterspellCut ? '反制检定：切割之语' : '反制检定：诗人激励'
  const choosingRay = prompt.trigger === 'ray_target_choice'
  const choosingFall = prompt.trigger === 'fall_damage'
  const choosingTemporaryHp = prompt.trigger === 'temporary_hp_choice'
  const choosingProtection = prompt.trigger === 'ally_attack_declared'
  const choosingOpportunity = prompt.trigger === 'opportunity_attack_offer'
  const choosingSharedDamage = prompt.trigger === 'area_shared_damage'
  const readyTitle = { readied_attack: '准备攻击机会', readied_spell: '准备法术机会', readied_move: '准备移动机会' }[prompt.trigger]
  const choosingReady = Boolean(readyTitle)
  const choiceLabel = choosingCounterspellCheck ? '检定选择' : choosingTemporaryHp ? '临时生命' : choosingRay ? '射线目标' : choosingSave ? '豁免选择' : choosingManeuver ? '战技' : '反应'
  const optionCountLabel = options.length > 0 ? `${options.length} 个可用${choiceLabel}` : `没有可用${choiceLabel}`

  if (!canReact) {
    return (
      <aside className="reaction-watch" role="status" aria-live="polite">
        <strong>{choosingCounterspellCheck ? '反制检定' : choosingTemporaryHp ? '临时生命选择' : choosingRay ? '下一束射线' : choosingSave ? '豁免选择' : choosingManeuver ? '战技选择' : '反应窗口'}</strong>
        <span>{prompt.automatic_reaction ? `${reactorLabel} 正在处理托管反应` : `${reactorLabel} 正在选择${choiceLabel}`}</span>
      </aside>
    )
  }

  if (prompt.trigger === 'maneuver_movement') return <ManeuverMovementPrompt
    key={prompt.pending_reaction_id} prompt={prompt} combat={combat} onReact={onReact}
    onCancel={onCancel} retryPending={retryPending} busy={busy} error={error} />
  if (prompt.trigger === 'weapon_damage_dice') return <WeaponDicePrompt key={prompt.pending_reaction_id}
    prompt={prompt} onReact={onReact} onCancel={onCancel} retryPending={retryPending} busy={busy} error={error} />

  return (
    <div
      className="reaction-prompt-layer"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={`${contextId} ${statusId}`}
      aria-live="polite"
    >
      <section className="reaction-prompt-card">
        <header className="reaction-prompt-head">
          <span className="reaction-prompt-icon" aria-hidden="true">⚡</span>
          <div>
            <p id={titleId} className="reaction-prompt-title">{choosingCounterspellCheck ? counterspellTitle : choosingFall ? '坠落时的羽落术' : choosingSharedDamage ? '共享伤害：切割之语' : choosingTemporaryHp ? '选择临时生命' : choosingRay ? '选择下一束射线目标' : choosingOpportunity ? '借机攻击机会' : choosingReady ? readyTitle : choosingProtection ? '护卫：攻击前选择' : choosingSave ? (prompt.trigger === 'failed_saving_throw' ? '豁免失败：不屈' : ['reaction_saving_throw', 'spell_save'].includes(prompt.trigger) ? '法术豁免：吟游激励' : '战技豁免：吟游激励') : choosingManeuver ? '攻击战技选择' : '反应触发'}</p>
            <p id={contextId} className="reaction-prompt-context">{context}</p>
          </div>
        </header>

        {meta.length > 0 && (
          <div className="reaction-prompt-meta">
            {meta.map(item => <span key={item}>{item}</span>)}
          </div>
        )}
        {damageOriginWarnings(prompt.damage_resolution_components).map(warning => (
          <p key={warning} className="reaction-prompt-context">{warning}</p>
        ))}
        {prompt.spell_casting_block_reason && <p className="reaction-prompt-context" role="status">
          {prompt.spell_casting_block_reason} 可放弃本次反应，继续结算。
        </p>}
        {choosingRay && <ol aria-label="已结算射线" className="reaction-prompt-results">
          {(prompt.ray_results || []).map(ray => <li key={ray.index}>
            第 {ray.index} 束 → {ray.target_state?.target_name || ray.target_id}：
            {ray.dice_detail?.cancelled ? '已取消，未造成伤害' : ray.attack_roll?.hit ? `${ray.damage} 点伤害` : '未命中'}
          </li>)}
        </ol>}

        <div id={statusId} className="reaction-prompt-status">
          <span>{optionCountLabel}</span>
          <span>{syncMessage || (prompt.automatic_reaction ? '托管角色正在自动处理反应' : '等待你的裁定')}</span>
        </div>

        {error && <p role="alert">{error}</p>}
        {retryPending && <div role="status">
          上次{choiceLabel}选择尚未确认，重试会取回原结果。
          <button className="btn-gold" disabled={busy} onClick={() => onReact()}>重试上次{choiceLabel}</button>
        </div>}
        <div className="reaction-prompt-actions" role="group" aria-label={choosingTemporaryHp ? '临时生命选择' : choosingManeuver ? '可用战技' : '可用反应'}>
          {!retryPending && fallOptions.length > 0 &&
            <FeatherFallChoice key={prompt.pending_reaction_id} prompt={prompt} options={fallOptions} busy={busy} onReact={onReact} />}
          {!retryPending && (options.length > 0 ? otherOptions.map((opt, i) => (
            opt.type === 'ready_spell' && prompt.release_targets
              ? <ReadySpellReleaseChoice key={prompt.pending_reaction_id} prompt={prompt} option={opt} busy={busy} onReact={onReact} /> :
            <button
              key={spellReactionOptionKey(opt) ?? `${opt.type}-${i}`}
              className="btn-gold reaction-prompt-action"
              title={reactionActionTitle(opt)}
              disabled={busy}
              onClick={() => onReact(opt.type, opt.target_id, opt.character_id || prompt.reactor_character_id,
                { ...opt, pending_spell_id: prompt.pending_spell_id,
                  pending_reaction_id: prompt.pending_reaction_id, combat_id: prompt.combat_id })}
            >
              <span>{opt.type === 'feather_fall' && (opt.feather_fall_source || opt.spell_slot_level) ? featherFallCastLabel(opt) : opt.label}</span>
              {opt.cost && <small>{opt.cost}</small>}
              {opt.type === 'absorb_elements' && opt.absorb_elements_damage_type && (
                <small>抵抗{localizedDamageType(opt.absorb_elements_damage_type)}
                  {opt.extra_damage_dice && (
                    <> · 下回合首次近战命中额外 {opt.extra_damage_dice} {localizedDamageType(opt.absorb_elements_damage_type)}伤害</>
                  )}
                </small>
              )}
              {opt.type === 'feather_fall' && opt.metamagic === 'subtle' && <small>仍须提供材料</small>}
              {(opt.type === 'counterspell' || choosingSharedDamage) && opt.effect && <small>{opt.effect}</small>}
              {opt.hp_outcome ? <ReactionOutcome outcome={opt.hp_outcome} /> : opt.hp_preview && (
                <small className="reaction-prompt-hp">{opt.hp_preview}</small>
              )}
            </button>
          )) : (
            <div className="reaction-prompt-empty" role="status">
              {closingAbsentManeuver ? cancelledContext : choosingTemporaryHp ? '当前无法接受新池，可以保留当前临时生命及其来源效果。' : choosingRay ? '当前没有可选目标，可以停止剩余射线。' : '当前没有可用反应，只能放弃反应窗口。'}
            </div>
          ))}
          <button disabled={busy || retryPending} className="btn-ghost reaction-prompt-decline" onClick={() => onCancel?.(prompt)}>
            {choosingCounterspellCheck ? (counterspellCut ? '不使用切割之语' : '保留原检定') : closingAbsentManeuver ? cancelledLabel : choosingSharedDamage ? '不使用切割之语' : choosingTemporaryHp ? `保留原池：${prompt.old_temporary_hp}点（${prompt.old_source_name}）` : choosingRay ? '停止剩余射线（不退还法术位）' : choosingOpportunity ? '忽略这次机会，保留反应' : choosingReady ? '忽略这次触发，保留反应' : prompt.trigger === 'spell_save' ? '不使用激励' : choosingSave ? '采用原结果' : choosingManeuver ? '不使用战技' : '放弃反应'}
          </button>
        </div>
      </section>
    </div>
  )
}

function FeatherFallChoice({ prompt, options, busy, onReact }) {
  const [checkedIds, setCheckedIds] = useState([])
  const limit = Math.min(prompt.max_targets ?? 5, 5)
  const selected = prompt.falling_targets.filter(target => checkedIds.includes(target.id)).slice(0, limit).map(target => target.id)
  return <>
    <fieldset className="reaction-prompt-targets" disabled={busy}>
      <legend>保护目标（最多 {limit} 名）</legend>
      {prompt.falling_targets.map(target => {
        const checked = selected.includes(target.id)
        return <label key={target.id}>
          <input type="checkbox" checked={checked} disabled={!checked && selected.length >= limit}
            onChange={() => setCheckedIds(checked ? selected.filter(id => id !== target.id) : [...selected, target.id])} />
          <span>{target.name}</span>
        </label>
      })}
    </fieldset>
    {options.map(option => <button key={spellReactionOptionKey(option)} type="button" className="btn-gold reaction-prompt-action"
      disabled={busy || !selected.length}
      onClick={() => onReact('feather_fall', option.target_id, option.character_id || prompt.reactor_character_id,
        { ...option, feather_fall_target_ids: selected,
          pending_reaction_id: prompt.pending_reaction_id, combat_id: prompt.combat_id })}>
      <span>{featherFallCastLabel(option)}（{selected.length} 名）</span>
      {option.cost && <small>{option.cost}</small>}
      {option.metamagic === 'subtle' && <small>仍须提供材料</small>}
    </button>)}
  </>
}

function ReactionOutcome({ outcome }) {
  const hasHp = outcome.hp_before !== undefined
  return (
    <span className="reaction-outcome-panel" aria-label="反应结果预览">
      <span className="reaction-outcome-caption">结果预览</span>
      {hasHp ? (
        <>
          <span>{outcome.no_reaction_label}</span>
          <b>{outcome.reaction_label}</b>
        </>
      ) : (
        <b>{outcome.hp_preview}</b>
      )}
      <em>{outcome.prevented_label}</em>
      {outcome.risk_label && <strong>{outcome.risk_label}</strong>}
    </span>
  )
}

function reactionActionTitle(option = {}) {
  return [option.label, option.cost, option.hp_preview, option.hp_outcome?.prevented_label, option.hp_outcome?.risk_label]
    .filter(Boolean)
    .join(' · ')
}
