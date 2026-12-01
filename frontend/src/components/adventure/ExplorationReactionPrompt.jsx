import { useId, useState } from 'react'
import { featherFallCastLabel, featherFallUsesSlot, formatCounterspellCheckRoll, isCounterspellCheck, selectedFeatherFallSource, spellReactionOptionKey } from '../../utils/combatReactionPrompt'
import { spellReactionMetamagic } from '../../utils/metamagic'

function reactionOption(prompt) {
  return prompt?.available_reactions?.[0] || prompt?.options?.[0] || {}
}

function featherFallOptions(prompt) {
  return prompt.options ?? prompt.available_reactions ?? [{}]
}

function featherFallChoice(option) {
  const source = selectedFeatherFallSource('feather_fall', option.feather_fall_source)
  return {
    ...spellReactionMetamagic('feather_fall', option),
    ...(source ? { feather_fall_source: source } : {}),
    ...(featherFallUsesSlot(source) && option.spell_slot_level != null ? { spell_slot_level: option.spell_slot_level } : {}),
  }
}

function FallingTargetsPrompt({ prompt, disabled, onResolve }) {
  const contextId = useId()
  const [checkedIds, setCheckedIds] = useState([])
  const limit = Math.min(prompt.max_targets || 5, 5)
  const targets = new Set(prompt.falling_targets.map(target => target.id))
  const selected = checkedIds.filter(id => targets.has(id)).slice(0, limit)
  function toggle(id) {
    setCheckedIds(selected.includes(id) ? selected.filter(value => value !== id)
      : selected.length < limit ? [...selected, id] : selected)
  }
  return <div className="exploration-reaction-prompt" role="dialog" aria-modal="true" aria-label="羽落术"
    aria-describedby={prompt.context ? contextId : undefined}>
    <h3>羽落术</h3>
    {prompt.context && <p id={contextId}>{prompt.context}</p>}
    <p>{prompt.reactor_character_name}可保护至多 {limit} 名正在坠落的生物。</p>
    <fieldset disabled={disabled}>
      <legend>保护目标（已选 {selected.length}）</legend>
      {prompt.falling_targets.map(target => <div key={target.id}>
        <label><input type="checkbox" checked={selected.includes(target.id)}
          disabled={selected.length >= limit && !selected.includes(target.id)}
          onChange={() => toggle(target.id)} /> {target.name}</label>
      </div>)}
    </fieldset>
    <div className="exploration-reaction-prompt__actions">
      {featherFallOptions(prompt).map(option => <button key={spellReactionOptionKey(option, 'feather_fall')}
        type="button" className="choice action" disabled={disabled || selected.length === 0}
        onClick={() => onResolve?.('feather_fall', prompt, { target_ids: selected, ...featherFallChoice(option) })}>
        <span className="body">{featherFallCastLabel(option)}
          {option.cost && <small>{option.cost}</small>}
          {option.metamagic === 'subtle' && <small>仍须提供材料</small>}
        </span>
      </button>)}
      <button type="button" className="choice" disabled={disabled}
        onClick={() => onResolve?.('decline', prompt)}>放弃反应</button>
    </div>
  </div>
}

function ShieldPrompt({ prompt, disabled, onResolve }) {
  const title = '探索陷阱：护盾术'
  const options = prompt.options ?? prompt.available_reactions ?? []
  const attackTotal = prompt.attack_total ?? options[0]?.attack_total
  const targetAc = prompt.target_ac ?? options[0]?.old_ac
  const preview = [
    Number.isFinite(attackTotal) && `攻击总值 ${attackTotal}`,
    Number.isFinite(targetAc) && `原 AC ${targetAc}`,
  ].filter(Boolean).join(' · ')
  const context = [prompt.reactor_character_name, prompt.context || prompt.trap_name].filter(Boolean).join(' · ')

  return <div className="exploration-reaction-prompt" role="dialog" aria-label={title} aria-modal="true" aria-live="polite">
    <h3>{title}</h3>
    {context && <p>{context}</p>}
    {preview && <p>{preview}</p>}
    <div className="exploration-reaction-prompt__actions">
      {options.map(option => {
        const oldAc = option.old_ac ?? targetAc
        return <button key={spellReactionOptionKey(option, 'shield')} type="button" className="choice action"
          disabled={disabled} onClick={() => onResolve?.('shield', prompt, option)}>
          <span className="body">{option.label}
            {option.cost && <small>{option.cost}</small>}
            {Number.isFinite(option.new_ac) && <small>AC {Number.isFinite(oldAc) ? `${oldAc} → ` : ''}{option.new_ac}</small>}
            {typeof option.blocked_attack === 'boolean'
              && <small>{option.blocked_attack ? '本次攻击将未命中' : '本次攻击仍命中'}</small>}
          </span>
        </button>
      })}
      <button type="button" className="choice" disabled={disabled || prompt.can_decline === false}
        onClick={() => onResolve?.('decline', prompt)}>放弃护盾术</button>
    </div>
  </div>
}

export default function ExplorationReactionPrompt({
  prompt,
  disabled = false,
  onResolve,
}) {
  if (!prompt) return null

  if (prompt.retry_pending) return <div className="exploration-reaction-prompt" role="dialog" aria-label="确认上次探索选择">
    <p>上次选择尚未确认。重试会取回原结果，不会再次消耗资源。</p>
    <button className="choice action" disabled={disabled} onClick={() => onResolve?.()}>重试上次探索选择</button>
  </div>

  if (prompt.type === 'feather_fall' && Array.isArray(prompt.falling_targets)) {
    return <FallingTargetsPrompt key={prompt.id} prompt={prompt} disabled={disabled} onResolve={onResolve} />
  }

  if (prompt.type === 'shield') return <ShieldPrompt prompt={prompt} disabled={disabled} onResolve={onResolve} />

  if (prompt.type === 'indomitable') return <div className="exploration-reaction-prompt" role="dialog"
    aria-label={prompt.save_kind === 'concentration' ? '维持专注：不屈' : '探索豁免：不屈'}>
    <h3>{prompt.save_kind === 'concentration' ? '维持专注：不屈' : '探索豁免：不屈'}</h3>
    <p>{prompt.reactor_character_name} · {prompt.context}</p>
    <p>{prompt.save_kind === 'concentration'
      ? `已受到${prompt.damage_applied}点伤害。本次选择只决定能否维持专注，不会再次扣除生命值；不消耗动作或反应。`
      : '保留原伤害骰，选择完成后才结算伤害和状态。不消耗动作或反应。'}</p>
    <div className="exploration-reaction-prompt__actions">
      {(prompt.options || []).map(option => <button key={option.indomitable_die || option.type} className="choice action"
        disabled={disabled} onClick={() => onResolve?.('indomitable', prompt, option)}>
        <span className="body">{option.label}<small>{option.cost}</small></span>
      </button>)}
      <button className="choice" disabled={disabled} onClick={() => onResolve?.('decline', prompt)}>保留原豁免结果</button>
    </div>
  </div>

  if (isCounterspellCheck(prompt.type)) {
    const cutting = prompt.type === 'cutting_words_counterspell_check'
    const title = cutting ? '反制检定：切割之语' : '反制检定：诗人激励'
    return <div className="exploration-reaction-prompt" role="dialog" aria-label={title} aria-modal="true">
      <h3>{title}</h3>
      <p>{prompt.reactor_character_name} · {prompt.context}</p>
      <p>{formatCounterspellCheckRoll(prompt.check_roll)}</p>
      <div className="exploration-reaction-prompt__actions">
        {(prompt.options || []).map(option => <button key={option.type} type="button" className="choice action"
          disabled={disabled} onClick={() => onResolve?.(option.type, prompt)}>
          <span className="body">{option.label}<small>{option.cost}</small></span>
        </button>)}
        <button type="button" className="choice" disabled={disabled}
          onClick={() => onResolve?.('decline', prompt)}>{cutting ? '不使用切割之语' : '保留原检定'}</button>
      </div>
    </div>
  }

  if (['absorb_elements', 'counterspell'].includes(prompt.type)) {
    const countering = prompt.type === 'counterspell'
    const fromTrap = prompt.trigger === 'trap_damage'
    const hazard = fromTrap ? '探索陷阱' : '返场危险'
    const title = countering ? '反制法术' : `${hazard}：吸收元素`
    return <div className="exploration-reaction-prompt"
      role="dialog" aria-label={title} aria-modal="true" aria-live="polite">
      <h3>{title}</h3>
      <p>{prompt.reactor_character_name} · {prompt.context}</p>
      {Number.isFinite(prompt.damage_before) && Number.isFinite(prompt.damage_after)
        && <p>{prompt.trap_name || hazard}预计造成 {prompt.damage_before} 点伤害，吸收后为 {prompt.damage_after} 点。</p>}
      <div className="exploration-reaction-prompt__actions">
        {(prompt.options || []).map(option => <button key={spellReactionOptionKey(option, prompt.type)} type="button"
          className="choice action" disabled={disabled} onClick={() => onResolve?.(prompt.type, prompt, option)}>
          <span className="body">{option.label}<small>{option.cost}</small>
            {countering && option.effect && <small>{option.effect}</small>}
            {!countering && option.extra_damage_dice
              && <small>期限内入战，下回合首次近战命中额外 {option.extra_damage_dice} 伤害</small>}</span>
        </button>)}
        <button type="button" className="choice" disabled={disabled || prompt.can_decline === false}
          onClick={() => onResolve?.('decline', prompt)}>{countering ? '放弃反制' : '放弃吸收'}</button>
      </div>
    </div>
  }

  const option = reactionOption(prompt)
  const choices = (prompt.type === 'feather_fall' ? featherFallOptions(prompt) : [{}])
    .map(option => ({ option, cast: featherFallChoice(option) }))
  const singleLegacyChoice = choices.length === 1 && Object.keys(choices[0].cast).length === 0
  const trapName = prompt.trap_name || 'Trap'
  const reactorName = prompt.reactor_character_name || 'Caster'
  const targetName = prompt.target_character_name || 'Target'
  const prevented = option.damage_prevented ?? prompt.damage_prevented ?? prompt.damage_before ?? 0
  const slot = option.slot_level || prompt.slot_level || ''
  const cost = choices[0]?.option.cost || option.cost || (slot ? `${slot} spell slot + reaction` : 'reaction')
  const damageLabel = `${prevented} fall damage`

  const titleId = 'exploration-reaction-prompt-title'
  const bodyId = 'exploration-reaction-prompt-body'
  const metaId = 'exploration-reaction-prompt-meta'
  const outcomesId = 'exploration-reaction-prompt-outcomes'

  return (
    <div
      className="exploration-reaction-prompt"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={`${bodyId} ${metaId} ${outcomesId}`}
      aria-live="polite"
    >
      <div className="exploration-reaction-prompt__eyebrow">Reaction</div>
      <div id={titleId} className="exploration-reaction-prompt__title">Feather Fall</div>
      <div id={bodyId} className="exploration-reaction-prompt__body">
        <b>{reactorName}</b> can protect <b>{targetName}</b> from <b>{trapName}</b>.
      </div>
      <div id={metaId} className="exploration-reaction-prompt__meta">
        <span>Prevents {damageLabel}</span>
        {singleLegacyChoice && <span>Costs {cost}</span>}
      </div>
      <div id={outcomesId} className="exploration-reaction-prompt__outcomes" aria-label="Reaction outcome preview">
        <span><b>Cast</b> prevents {damageLabel}.</span>
        <span><b>Decline</b> lets {targetName} take the saved fall damage.</span>
      </div>
      <div className="exploration-reaction-prompt__actions">
        {choices.map(({ option: choice, cast }) => {
          const hasCastOptions = Object.keys(cast).length > 0
          return <button key={spellReactionOptionKey(choice, 'feather_fall')} type="button" className="choice action" disabled={disabled}
            onClick={() => hasCastOptions ? onResolve?.('feather_fall', prompt, cast) : onResolve?.('feather_fall', prompt)}>
            <span className="idx" aria-hidden="true">FF</span>
            <span className="body">{hasCastOptions ? featherFallCastLabel(choice) : 'Cast Feather Fall'}
              {!singleLegacyChoice && choice.cost && <small>{choice.cost}</small>}
              {cast.metamagic && <small>仍须提供材料</small>}
            </span>
          </button>
        })}
        <button
          type="button"
          className="choice"
          disabled={disabled}
          onClick={() => onResolve?.('decline', prompt)}
        >
          <span className="idx" aria-hidden="true">No</span>
          <span className="body">Decline</span>
        </button>
      </div>
    </div>
  )
}
