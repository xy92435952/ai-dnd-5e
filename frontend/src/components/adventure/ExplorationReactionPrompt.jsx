function reactionOption(prompt) {
  return prompt?.available_reactions?.[0] || prompt?.options?.[0] || {}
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

  const option = reactionOption(prompt)
  const trapName = prompt.trap_name || 'Trap'
  const reactorName = prompt.reactor_character_name || 'Caster'
  const targetName = prompt.target_character_name || 'Target'
  const prevented = option.damage_prevented ?? prompt.damage_prevented ?? prompt.damage_before ?? 0
  const slot = option.slot_level || prompt.slot_level || ''
  const cost = option.cost || (slot ? `${slot} spell slot + reaction` : 'reaction')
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
        <span>Costs {cost}</span>
      </div>
      <div id={outcomesId} className="exploration-reaction-prompt__outcomes" aria-label="Reaction outcome preview">
        <span><b>Cast</b> prevents {damageLabel}.</span>
        <span><b>Decline</b> lets {targetName} take the saved fall damage.</span>
      </div>
      <div className="exploration-reaction-prompt__actions">
        <button
          type="button"
          className="choice action"
          disabled={disabled}
          onClick={() => onResolve?.('feather_fall', prompt)}
        >
          <span className="idx" aria-hidden="true">FF</span>
          <span className="body">Cast Feather Fall</span>
        </button>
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
