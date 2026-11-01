import { useState } from 'react'
import { charactersApi } from '../api/client'
import { pactTomePlan } from '../utils/pactTome'
import PactTomeChoices from './PactTomeChoices'

export default function PactTomeLearningPanel({ character, options, blocked, onChanged, onError }) {
  const [selection, setSelection] = useState(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const view = character.derived?.pact_tome
  if (!view?.eligible && !view?.error) return null
  const plan = pactTomePlan(character.char_class, character.level, selection, options, character.spell_source_policy)
  const disabled = blocked || busy || character.command_context?.combat_active
  const replace = async mode => {
    setBusy(true)
    setNotice('')
    try {
      const result = await charactersApi.replacePactTome(character.id, { book_id:view.book_id, mode })
      setNotice(result.narration || '')
      onChanged(result.character_snapshot)
    } catch (error) { onError(error.message) }
    finally { setBusy(false) }
  }
  return <section className="panel racial-cantrip-learning-panel" aria-label="书契">
    <h2>契约恩赐 · 书契</h2>
    {view.error ? <p role="alert">{view.error}</p> : view.selected?.length ? <>
      <p>已学：{view.selected.join('、')} · 魅力施法 · 不占职业名额</p>
      <p>{view.book_present ? '影之书在随身背包中。' : '影之书不在身边，书契授予的戏法暂不可用。'}</p>
      {view.book_state === 'ash' && <p>影之书已在死亡时化灰，复活后需要重新举行仪式。</p>}
      {view.replacement_scheduled ? <p role="status">已安排在下次短休或长休的第一小时重造。{' '}
        <button type="button" className="btn-ghost" disabled={disabled} onClick={() => replace('cancel')}>取消重造安排</button>
      </p> : !view.book_present && <>
        <p>重造需要一小时游戏时间，完成后销毁旧书，保留原来的三个戏法。仪式中断则不获得新书。</p>
        {!character.session_id && <p>进入战役后可以重造影之书。</p>}
        <div className="inventory-item-actions">
          <button type="button" className="btn-gold" disabled={disabled || !character.session_id || Boolean(character.pending_activity_command)}
            onClick={() => replace('ritual')}>重造影之书（1小时）</button>
          <button type="button" className="btn-ghost" disabled={disabled || !character.session_id || Boolean(character.pending_activity_command)}
            onClick={() => replace('during_rest')}>随下次休息重造</button>
        </div>
      </>}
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
    {notice && <p role="status">{notice}</p>}
  </section>
}
