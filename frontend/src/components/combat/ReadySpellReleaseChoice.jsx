import { useState } from 'react'

export default function ReadySpellReleaseChoice({ prompt, option, busy, onReact }) {
  const { required_target_id: requiredId, min_targets: minTargets = 1,
    max_targets: maxTargets, candidates, dart_count: dartCount } = prompt.release_targets
  const [selected, setSelected] = useState(() => requiredId ? Array(dartCount || 1).fill(requiredId) : [])
  return <div className="reaction-prompt-action">
    <fieldset disabled={busy}>
      <legend>{dartCount ? `释放 ${dartCount} 枚魔法飞弹`
        : minTargets === maxTargets ? `选择 ${minTargets} 个释放目标` : `释放目标（最多 ${maxTargets} 个）`}</legend>
      <p>{dartCount ? '第一枚指向触发目标，其余可分配给可见生物；全部同时命中。'
        : requiredId ? '触发移动的目标已选定，可追加其他可见目标。'
        : '从当前范围内选择受术生物。'}</p>
      {dartCount ? selected.map((targetId, index) => <label key={index} style={{ display: 'block', marginBottom: '0.5rem' }}>
        第 {index + 1} 枚
        <select aria-label={`释放第 ${index + 1} 枚飞弹目标`} disabled={index === 0} value={targetId}
          onChange={event => setSelected(previous => previous.map((value, i) => i === index ? event.target.value : value))}>
          {candidates.map(target => <option key={target.id} value={target.id}>{target.name}</option>)}
        </select>
      </label>) : candidates.map(target => <label key={target.id} style={{ display: 'block', marginBottom: '0.5rem' }}>
        <input type="checkbox" checked={selected.includes(target.id)}
          disabled={target.id === requiredId || (!selected.includes(target.id) && selected.length >= maxTargets)}
          onChange={event => setSelected(previous => event.target.checked
            ? [...previous, target.id] : previous.filter(id => id !== target.id))} />
        {' '}{target.name}{target.id === requiredId ? '（触发目标）' : ''}
      </label>)}
    </fieldset>
    <button className="btn-gold" disabled={busy || selected.length < minTargets} onClick={() => onReact(option.type,
      option.target_id, option.character_id || prompt.reactor_character_id,
      { ...option, ready_spell_target_ids: [...selected], pending_reaction_id: prompt.pending_reaction_id,
        combat_id: prompt.combat_id })}>
      {option.label}（{selected.length} {dartCount ? '枚飞弹' : '个目标'}）
    </button>
    {option.cost && <small>{option.cost}</small>}
  </div>
}
