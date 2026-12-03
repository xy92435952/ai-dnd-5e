import { useState } from 'react'
import { charactersApi } from '../api/client'
import { illusionCantripPlan } from '../utils/illusionCantrip'
import IllusionCantripChoice from './IllusionCantripChoice'

export default function IllusionCantripLearningPanel({ character, options, blocked, onChanged, onError }) {
  const [selection, setSelection] = useState('')
  const [busy, setBusy] = useState(false)
  const plan = illusionCantripPlan(character, options, selection)
  if (!character.derived?.illusion_cantrip || !plan.active) return null
  const disabled = busy || blocked || character.command_context?.combat_active

  async function confirmChoice() {
    setBusy(true)
    try {
      const result = await charactersApi.learnIllusionCantrip(character.id, {
        expected_level: character.level,
        ...(plan.selected && { illusion_cantrip: plan.selected }),
      })
      onChanged(result.character_snapshot)
    } catch (error) { onError(error.message) }
    finally { setBusy(false) }
  }

  return <section className="panel racial-cantrip-learning-panel" aria-label="幻术学派戏法">
    <h2>幻术学派的额外戏法</h2>
    {plan.learned
      ? <p>已学 {plan.learned.name} · 智力施法 · 不占普通职业戏法名额</p>
      : <>
        <IllusionCantripChoice plan={plan} disabled={disabled} onChange={setSelection} />
        <button type="button" className="btn-gold" disabled={disabled || !plan.valid} onClick={confirmChoice}>
          确认额外戏法
        </button>
      </>}
  </section>
}
