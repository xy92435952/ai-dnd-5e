import { useState } from 'react'
import { charactersApi } from '../api/client'
import { knownMetamagic, metamagicPlan } from '../utils/metamagic'
import MetamagicChoices from './MetamagicChoices'

export default function MetamagicLearningPanel({ character, options, blocked, onChanged, onError }) {
  const [selection, setSelection] = useState(null)
  const [busy, setBusy] = useState(false)
  const known = knownMetamagic(character)
  const plan = metamagicPlan(character.char_class, character.level, selection, known)
  if (!plan.capacity) return null
  const remaining = plan.capacity - known.length
  return <section className="panel metamagic-learning-panel" aria-label="超魔学习">
    <h2>超魔</h2>
    <p>已学：{known.map(id => options?.[id]?.label || id).join('、') || '尚未选择'}</p>
    {remaining > 0 ? <>
      <p>还有 {remaining} 项可补选。补选不消耗术法点，不会替换已有选项。</p>
      <MetamagicChoices plan={plan} options={options} disabled={blocked || busy} onChange={setSelection} />
      <button type="button" className="btn-gold" disabled={blocked || busy || !plan.valid || character.command_context?.combat_active}
        onClick={async () => {
          setBusy(true)
          try {
            const result = await charactersApi.learnMetamagic(character.id, { expected_level: character.level, metamagic_choices: plan.selected })
            onChanged(result.character_snapshot)
            setSelection(null)
          } catch (error) { onError(error.message) }
          finally { setBusy(false) }
        }}>确认补选超魔</button>
    </> : <p>已学选项已保存，按法术实际支持范围使用。</p>}
  </section>
}
