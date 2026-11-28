import { useState } from 'react'
import SpellPointPicker from './SpellPointPicker'

export default function DelayedSpellCompletion({ choice, combat, playerId, selectedTarget, disabled, onComplete }) {
  const [point, setPoint] = useState('')
  const origin = choice.destination || choice.aoe_center
  const originalCell = origin?.split('_').slice(0, 2).join('_').split(':')[0]
  const completionPoint = point && originalCell ? point + origin.slice(originalCell.length) : null
  const complete = aim => onComplete({ delayedSpellId: choice.pending_spell_id, ...aim })

  return <div className="combat-recovery-banner">
    <span role="status">{choice.spell_name}受迟缓延后。{!choice.available && '下个回合可用动作完成。'}</span>
    {choice.available && <>
      <button type="button" className="btn-primary" disabled={disabled} onClick={() => complete()}>完成施法</button>
      {choice.target_ids?.length > 0 && selectedTarget && !choice.target_ids.includes(selectedTarget) &&
        <button type="button" className="btn-fantasy" disabled={disabled}
          onClick={() => complete({ completionTargetIds: [selectedTarget] })}>改用所选目标完成</button>}
      {originalCell && <details>
        <summary>改选落点</summary>
        <SpellPointPicker combat={combat} playerId={playerId} teleport={Boolean(choice.destination)}
          allowBlockedCenter={!choice.destination} value={point || originalCell} onChange={setPoint} />
        <button type="button" className="btn-fantasy" disabled={disabled || !completionPoint || point === originalCell}
          onClick={() => complete(choice.destination
            ? { completionDestination: completionPoint } : { completionAoeCenter: completionPoint })}>在新落点完成</button>
      </details>}
    </>}
  </div>
}
