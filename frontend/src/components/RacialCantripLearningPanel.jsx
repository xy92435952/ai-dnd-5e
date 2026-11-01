import { useState } from 'react'
import { charactersApi } from '../api/client'
import { spellSourceAllowed } from '../utils/spellSources'
import RacialCantripChoice from './RacialCantripChoice'

export default function RacialCantripLearningPanel({ character, options, blocked, onChanged, onError }) {
  const [selection, setSelection] = useState('')
  const [busy, setBusy] = useState(false)
  const view = character.racial_cantrip_learning
  if (!view?.eligible && !view?.error) return null
  const choices = (options?.class_cantrips?.Wizard || []).filter(name =>
    spellSourceAllowed(name, options?.spell_source_catalog, character.spell_source_policy))
  return <section className="panel racial-cantrip-learning-panel" aria-label="种族戏法">
    <h2>高等精灵戏法</h2>
    {view.error ? <p role="alert">{view.error}</p> : view.selected ?
      <p>已学：{view.selected.name} · 智力施法 · 不占职业名额</p> : <>
        <p>这名角色尚未选择种族戏法。补选一次即可保存到角色中。</p>
        <RacialCantripChoice options={choices} value={selection} onChange={setSelection}
          disabled={blocked || busy || character.command_context?.combat_active} />
        <button type="button" className="btn-gold"
          disabled={blocked || busy || !choices.includes(selection) || character.command_context?.combat_active}
          onClick={async () => {
            setBusy(true)
            try {
              const result = await charactersApi.learnRacialCantrip(character.id,
                { expected_level: character.level, racial_cantrip: selection })
              onChanged(result.character_snapshot)
            } catch (error) { onError(error.message) }
            finally { setBusy(false) }
          }}>确认种族戏法</button>
      </>}
  </section>
}
