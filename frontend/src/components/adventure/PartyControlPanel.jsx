export default function PartyControlPanel({ party, selectedId, controllers, controlledIds, editableIds,
  disabled, pending, onSelect, onChangeControl, onAiAction, showActorSelect = true }) {
  const actors = party.filter(character => controlledIds.includes(character.id))
  const selected = party.find(character => character.id === selectedId)
  return (
    <section className="party-control-panel" aria-label="角色控制">
      {showActorSelect && <label>行动角色
        <select aria-label="行动角色" value={selectedId || ''} disabled={disabled || pending || !actors.length}
          onChange={event => onSelect(event.target.value)}>
          {!actors.length && <option value="">请先收回角色控制权</option>}
          {actors.map(character => <option key={character.id} value={character.id}>{character.name}</option>)}
        </select>
      </label>}
      <details className="party-control-options"><summary>角色托管设置</summary><div className="party-control-option-list">
      {editableIds.map(id => {
        const character = party.find(item => item.id === id)
        if (!character) return null
        const ai = controllers[id]?.kind === 'ai'
        return <button key={id} className="btn-fantasy" disabled={disabled}
          onClick={() => onChangeControl(id, ai ? 'human' : 'ai')}>
          {character.name}：{ai ? '收回控制' : '交给 AI'}
        </button>
      })}
      </div></details>
      {onAiAction && selected && controllers[selected.id]?.kind === 'ai' && (
        <button className="btn-fantasy" disabled={disabled} onClick={() => onAiAction(selected.id)}>
          让 {selected.name} 行动一次
        </button>
      )}
    </section>
  )
}
