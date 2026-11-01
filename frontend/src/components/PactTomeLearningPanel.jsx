import { useState } from 'react'
import { charactersApi } from '../api/client'
import { pactTomePlan } from '../utils/pactTome'
import PactTomeChoices from './PactTomeChoices'

export default function PactTomeLearningPanel({ character, options, blocked, onChanged, onError }) {
  const [selection, setSelection] = useState(null)
  const [busy, setBusy] = useState(false)
  const view = character.derived?.pact_tome
  if (!view?.eligible && !view?.error) return null
  const plan = pactTomePlan(character.char_class, character.level, selection, options, character.spell_source_policy)
  const disabled = blocked || busy || character.command_context?.combat_active
  return <section className="panel racial-cantrip-learning-panel" aria-label="书契">
    <h2>契约恩赐 · 书契</h2>
    {view.error ? <p role="alert">{view.error}</p> : view.selected?.length ? <>
      <p>已学：{view.selected.join('、')} · 魅力施法 · 不占职业名额</p>
      <p>{view.book_present ? '影之书在随身背包中。' : '影之书不在身边，书契授予的戏法暂不可用。'}</p>
    </> : view.other_boon ? <p>已有其他契约恩赐，不能同时选择书契。</p> : <>
      <PactTomeChoices plan={plan} disabled={disabled} onChange={setSelection} />
      <button className="btn-gold" type="button" disabled={disabled || !plan.valid || selection === null}
        onClick={async () => {
          setBusy(true)
          try {
            const result = await charactersApi.learnPactTome(character.id, { expected_level:character.level, tome_cantrips:selection })
            onChanged(result.character_snapshot)
          } catch (error) { onError(error.message) }
          finally { setBusy(false) }
        }}>确认书契与影之书</button>
    </>}
  </section>
}
