import { useState } from 'react'
import { charactersApi } from '../api/client'
import { magicalSecretsPlan } from '../utils/magicalSecrets'
import MagicalSecretsChoices from './MagicalSecretsChoices'

export default function MagicalSecretsLearningPanel({ character, options, blocked, onChanged, onError }) {
  const [selection, setSelection] = useState({})
  const [adopt, setAdopt] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const view = character?.derived?.magical_secrets
  const plan = magicalSecretsPlan(character, options, selection, { adoptExisting:adopt })
  if (!view?.eligible || (!plan.groups.length && !view.error)) return null
  const disabled = blocked || busy || character.command_context?.combat_active || view.record_error
  const pending = plan.groups.some(group => !group.saved.length)
  return <section className="panel racial-cantrip-learning-panel" aria-label="魔法奥秘">
    <h2>魔法奥秘</h2>
    {view.error && <p role="alert">{view.error}</p>}
    {!view.record_error && <>
      {pending && <label><input type="checkbox" checked={adopt} disabled={disabled}
        onChange={event => { setAdopt(event.target.checked); setSelection({}) }} />
        核对旧角色：允许把所选的已有法术归属到这组名额
      </label>}
      {adopt && <p>已有法术会保留原名称，不重复添加。请按原角色构筑选择；本入口不能更换已经确认的魔法奥秘。</p>}
      <MagicalSecretsChoices plan={plan} disabled={disabled} onChange={setSelection} />
      {pending && <button type="button" className="btn-gold" disabled={disabled || !plan.valid || !plan.hasSelection}
        onClick={async () => {
          setBusy(true); setNotice('')
          try {
            const result = await charactersApi.learnMagicalSecrets(character.id, {
              expected_level:character.level, magical_secrets:plan.selected, adopt_existing:adopt,
            })
            setSelection({}); setNotice('魔法奥秘已保存。')
            onChanged(result.character_snapshot)
          } catch (error) { onError(error.message) }
          finally { setBusy(false) }
        }}>确认魔法奥秘</button>}
      <p>之后升级时，可使用共用的一次替换名额换成诗人列表法术；原名额归属保留。戏法替换尚未开放。</p>
    </>}
    {notice && <p role="status">{notice}</p>}
  </section>
}
