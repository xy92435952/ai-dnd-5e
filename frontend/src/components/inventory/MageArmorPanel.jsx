import { useEffect, useState } from 'react'
import { charactersApi } from '../../api/client'
import { formatConditionWithDuration } from '../../utils/conditionRules'

export default function MageArmorPanel({ character, busy, onCommand }) {
  const [options, setOptions] = useState(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [selectedTarget, setSelectedTarget] = useState('')
  const [selectedLevel, setSelectedLevel] = useState(1)
  const context = character.command_context || {}
  useEffect(() => {
    let current = true
    if (!character.session_id || busy) return
    setOptions(null)
    setError('')
    charactersApi.mageArmorOptions(character.id).then(value => {
      if (current) setOptions(value)
    }).catch(failure => { if (current) setError(failure.message) })
    return () => { current = false }
  }, [character.id, character.session_id, context.expected_session_revision, context.expected_turn_token, busy, refresh])
  if (!character.session_id) return null
  if (!error && (!options || (!options.can_cast && !options.effects?.length))) return null
  const targets = options?.targets || []
  const target = targets.find(item => item.id === selectedTarget) || targets.find(item => item.id === character.id)
  const resources = options?.resources || []
  const resource = resources.find(item => item.level === selectedLevel) || resources[0]
  const blocked = Boolean(busy || options?.disabled_reason || !options)
  const reason = options?.disabled_reason || options?.cast_reason || target?.reason
    || (!resource ? '没有可用法术位或免费次数' : '')
  return <section className="inventory-section" aria-label="魔法护甲施放与解除">
    <h3>魔法护甲 · 冒险防护</h3>
    {error && <p role="alert">{error}</p>}
    <button type="button" className="btn-ghost" disabled={busy} onClick={() => setRefresh(value => value + 1)}>刷新护甲效果</button>
    {options && <>
      <p>{options.description}</p>
      {options.disabled_reason && <p role="status">{options.disabled_reason}</p>}
      {options.can_cast && <>
        <label>防护目标 <select aria-label="魔法护甲目标" value={target?.id || ''} disabled={blocked || options.combat_active}
          onChange={event => setSelectedTarget(event.target.value)}>
          {targets.map(item => <option key={item.id} value={item.id} disabled={Boolean(item.reason)}>
            {item.name} · AC {item.ac}{item.active ? ' · 已有护甲' : ''}{item.reason ? ` · ${item.reason}` : ''}
          </option>)}
        </select></label>{' '}
        <label>消耗 <select aria-label="魔法护甲施法资源" value={resource?.level || ''} disabled={blocked || options.combat_active}
          onChange={event => setSelectedLevel(Number(event.target.value))}>
          {resources.map(item => <option key={item.level} value={item.level}>{item.label} · 剩余 {item.remaining}</option>)}
        </select></label>
        {reason && <p>{reason}</p>}
        {target?.active && <p>重新施放会刷新持续时间，AC 不会叠加。</p>}
        <button type="button" className="btn-gold" disabled={blocked || Boolean(reason) || !target || !resource}
          onClick={() => onCommand({ operation: 'cast', target_id: target.id, spell_level: resource.level })}>
          {busy ? '确认中…' : '施放魔法护甲'}
        </button>
      </>}
      {options.effects?.length > 0 && options.dismiss_reason && <p>{options.dismiss_reason}</p>}
      {(options.effects || []).map(effect => <div key={effect.effect_id} className="inventory-item-actions">
        <span>{effect.name} · {formatConditionWithDuration('mage_armor', { mage_armor: { duration_rounds: effect.duration_rounds } })}</span>{' '}
        <button type="button" className="btn-ghost" disabled={blocked || Boolean(options.dismiss_reason)}
          title={options.dismiss_reason || '由原施法者花费一个动作解除'} aria-label={`解除 ${effect.name} 的魔法护甲（一个动作）`}
          onClick={() => onCommand({ operation: 'dismiss', target_id: effect.target_id, effect_id: effect.effect_id })}>
          解除（一个动作）
        </button>
      </div>)}
    </>}
  </section>
}
