import { useState } from 'react'

export default function ReadySpellReleaseChoice({ prompt, option, busy, onReact }) {
  const { required_target_id: requiredId, max_targets: maxTargets, candidates } = prompt.release_targets
  const [selected, setSelected] = useState([requiredId])
  return <div className="reaction-prompt-action">
    <fieldset disabled={busy}>
      <legend>释放目标（最多 {maxTargets} 个）</legend>
      <p>触发移动的目标已选定，可追加其他可见目标。</p>
      {candidates.map(target => <label key={target.id} style={{ display: 'block', marginBottom: '0.5rem' }}>
        <input type="checkbox" checked={selected.includes(target.id)}
          disabled={target.id === requiredId || (!selected.includes(target.id) && selected.length >= maxTargets)}
          onChange={event => setSelected(previous => event.target.checked
            ? [...previous, target.id] : previous.filter(id => id !== target.id))} />
        {' '}{target.name}{target.id === requiredId ? '（触发目标）' : ''}
      </label>)}
    </fieldset>
    <button className="btn-gold" disabled={busy} onClick={() => onReact(option.type,
      option.target_id, option.character_id || prompt.reactor_character_id,
      { ...option, ready_spell_target_ids: [...selected], pending_reaction_id: prompt.pending_reaction_id,
        combat_id: prompt.combat_id })}>
      {option.label}（{selected.length} 个目标）
    </button>
    {option.cost && <small>{option.cost}</small>}
  </div>
}
