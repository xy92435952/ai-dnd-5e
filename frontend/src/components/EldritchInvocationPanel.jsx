import { useState } from 'react'
import { charactersApi } from '../api/client'
import { MASK_OF_MANY_FACES } from '../utils/disguise'

export default function EldritchInvocationPanel({ character, blocked, onChanged, onError }) {
  const [busy, setBusy] = useState(false)
  const view = character.derived?.eldritch_invocations
  if (!view) return null
  const enabled = character.spell_source_policy?.allowed_books?.includes('PHB2014') ?? true
  const learn = async () => {
    setBusy(true)
    try {
      const result = await charactersApi.learnEldritchInvocation(character.id, {
        expected_level: character.level,
        invocation: MASK_OF_MANY_FACES,
      })
      onChanged(result.character_snapshot)
    } catch (error) {
      onError(error.message)
    } finally {
      setBusy(false)
    }
  }
  return <section className="panel racial-cantrip-learning-panel" aria-label="魔能祈唤">
    <h2>魔能祈唤</h2>
    <p>剩余选择：{view.choices_remaining}</p>
    <p>万面大师（Mask of Many Faces）：随意施放一环易容术，无需消耗法术位。</p>
    {view.mask_of_many_faces ? <p role="status">已学习万面大师</p>
      : <button className="btn-gold" type="button" onClick={learn}
        disabled={blocked || busy || character.command_context?.combat_active || !view.choices_remaining || !enabled}>
        学习万面大师
      </button>}
  </section>
}
