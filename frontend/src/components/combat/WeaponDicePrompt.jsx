import { useState } from 'react'

export default function WeaponDicePrompt({ prompt, onReact, onCancel, busy, retryPending, error }) {
  const [selected, setSelected] = useState(() => (prompt.dice || []).filter(d => d.value === 1 || d.value === 2).map(d => d.index))
  const cancelled = prompt.cancellation_reason === 'participant_absent'
  return <div className="reaction-prompt-layer" role="dialog" aria-modal="true" aria-label="巨武器战斗：选择重掷骰子">
    <section className="reaction-prompt-card">
      <h3>巨武器战斗：选择重掷骰子</h3>
      <p>{prompt.context}</p>
      <fieldset disabled={busy || retryPending || cancelled}>
        <legend>本次武器伤害骰</legend>
        {(prompt.dice || []).map(d => <label key={d.index} style={{ display: 'block', padding: '8px' }}>
          <input type="checkbox" disabled={d.value !== 1 && d.value !== 2} checked={selected.includes(d.index)}
            onChange={event => setSelected(values => event.target.checked ? [...values, d.index] : values.filter(i => i !== d.index))} />
          第 {d.index + 1} 颗{d.critical ? '（重击）' : ''}：{d.value} / d{prompt.faces}
        </label>)}
      </fieldset>
      {error && <p role="alert">{error}</p>}
      {retryPending ? <><p role="status">上次骰子选择尚未确认，重试会取回原结果。</p>
        <button className="btn-gold" disabled={busy} onClick={() => onReact()}>重试上次选择</button></> :
        !cancelled && <button className="btn-gold" disabled={busy || !selected.length} onClick={() => onReact('gwf_reroll', prompt.target_id,
          prompt.reactor_character_id, { pending_reaction_id: prompt.pending_reaction_id, combat_id: prompt.combat_id, gwf_dice: selected })}>
          重掷所选 {selected.length} 颗骰子
        </button>}
      <button className="btn-ghost" disabled={busy || retryPending} onClick={() => onCancel?.(prompt)}>{cancelled ? '结束已取消的攻击' : '保留全部原骰'}</button>
    </section>
  </div>
}
