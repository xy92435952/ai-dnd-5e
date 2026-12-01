/**
 * PrepareSpellsModal: long-rest spell preparation.
 *
 * The backend remains authoritative for spell-list validity and prepared limits.
 * This modal mirrors those options so prepared casters can choose from their
 * class list plus subclass expanded spells, while spellbook/known casters keep
 * their narrower source lists.
 */
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import CharacterCommandRecovery from '../inventory/CharacterCommandRecovery'
import RuleSupportNote from '../RuleSupportNote'
import { charactersApi } from '../../api/client'
import { getClassEnKey, subclassSpellDetailsForLevel } from '../../utils/characterCreate'
import GrantedSubclassSpells from '../GrantedSubclassSpells'
import Overlay from './Overlay'
import { BookIcon } from '../Icons'
import { spellReferencesForOptions } from '../../utils/spellReferences'
import { spellSourceAllowed } from '../../utils/spellSources'

const HALF_PREPARED_CLASSES = new Set(['Artificer', 'Paladin'])

function getSpellName(spell) {
  return typeof spell === 'string' ? spell : spell?.name
}

function isLeveledSpell(spell) {
  if (typeof spell === 'string') return true
  const level = Number(spell?.level)
  return !Number.isFinite(level) || level > 0
}

function uniqueSpellNames(spells = []) {
  const seen = new Set()
  const names = []
  ;(spells || []).forEach((spell) => {
    const name = getSpellName(spell)
    if (!name || seen.has(name)) return
    seen.add(name)
    names.push(name)
  })
  return names
}

function buildAvailableSpellNames(player = {}, options = {}, classKey = '', preparationType = '') {
  const knownSpells = uniqueSpellNames(player.known_spells || [])
  if (preparationType === 'known' || preparationType === 'spellbook') {
    return knownSpells
  }

  if (preparationType !== 'prepared') {
    return knownSpells
  }

  const level = Number(player.level) || 1
  const classSpells = options?.class_spell_details?.[classKey] || options?.class_spells?.[classKey] || []
  if (classKey === 'Artificer') {
    const maxRank = Math.min(5, Math.ceil(level / 4))
    return uniqueSpellNames(classSpells.filter(spell => spell.level > 0 && spell.level <= maxRank
      && spellSourceAllowed(spell.name, options?.spell_source_catalog, player.spell_source_policy)))
  }
  const subclassSpells = subclassSpellDetailsForLevel(options, player.subclass, level)
  const spellNames = uniqueSpellNames(
    [...classSpells, ...subclassSpells.filter(spell => !spell.always_prepared && !spell.bonus_known)].filter(isLeveledSpell),
  )

  return spellNames.length ? spellNames : knownSpells
}

function maxPreparedSpells(player = {}, classKey = '', spellMod = 0, preparationType = '') {
  if (preparationType === 'known') {
    return uniqueSpellNames(player.known_spells || []).length
  }

  const level = Number(player.level) || 1
  if (preparationType === 'prepared' && HALF_PREPARED_CLASSES.has(classKey)) {
    return Math.max(1, Math.floor(level / 2) + spellMod)
  }
  return Math.max(1, level + spellMod)
}

function setsEqual(a, b) {
  if (a.size !== b.size) return false
  return [...a].every(item => b.has(item))
}

function preparationTypeLabel(type) {
  if (type === 'known') return '已知施法者'
  if (type === 'spellbook') return '法术书'
  if (type === 'prepared') return '每日准备'
  return '角色法术'
}

const subscribeCommands = callback => {
  window.addEventListener('character-command-change', callback)
  return () => window.removeEventListener('character-command-change', callback)
}

export default function PrepareSpellsModal({ player, onSave, onClose, onRecovered }) {
  const savingRef = useRef(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const pendingCommand = useSyncExternalStore(subscribeCommands, () => charactersApi.pendingCommand?.(player.id) || null)
  const derived = player.derived || {}
  const mods = derived.ability_modifiers || {}
  const spellMod = derived.spell_ability ? (mods[derived.spell_ability] || 0) : 0
  const classKey = getClassEnKey(player.char_class)
  const [options, setOptions] = useState(null)
  const [optionsFailed, setOptionsFailed] = useState(false)
  const references = useMemo(() => spellReferencesForOptions(options || {}, player), [options, player])
  const preparationType = options?.spell_preparation_type?.[classKey] || player.preparation_type || ''
  const domainSpells = useMemo(() => {
    if (classKey !== 'Cleric') return []
    const details = subclassSpellDetailsForLevel(options, player.subclass, player.level)
      .filter(spell => spell.always_prepared)
    return details.length ? details : (player.always_prepared_spells || []).map(name => ({ name }))
  }, [classKey, options, player.subclass, player.level, player.always_prepared_spells])
  const domainNames = useMemo(() => new Set(domainSpells.map(spell => references.canonical(spell.name))),
    [domainSpells, references])
  const availableSpellNames = useMemo(
    () => [...new Set(buildAvailableSpellNames(player, options || {}, classKey, preparationType)
      .map(references.canonical).filter(name => !domainNames.has(name)))],
    [player, options, classKey, preparationType, references, domainNames],
  )
  const maxPrepared = maxPreparedSpells(player, classKey, spellMod, preparationType)
  const knownCasterLocked = preparationType === 'known'
  const preparationBlocked = Boolean(player.preparation && !player.preparation.available && !knownCasterLocked)
  const typeLabel = preparationTypeLabel(preparationType)

  const [selected, setSelected] = useState(() => new Set(
    (player.prepared_spells || []).filter(name => !domainNames.has(references.canonical(name))),
  ))

  useEffect(() => {
    let active = true
    charactersApi.options()
      .then((data) => {
        if (active) setOptions(data || {})
      })
      .catch(() => {
        if (active) { setOptions({}); setOptionsFailed(true) }
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    if (knownCasterLocked) {
      setSelected(new Set(availableSpellNames))
      return
    }
    if (options === null) return

    setSelected((prev) => {
      // Preserve unresolved selections so a failed lookup cannot erase a saved
      // preparation. Only reconcile equivalent names after the catalog loads.
      const next = new Set([...prev].map(references.canonical).filter(name => !domainNames.has(name)))
      return setsEqual(prev, next) ? prev : next
    })
  }, [availableSpellNames, knownCasterLocked, options, references, domainNames])

  const identityIssues = [...new Set([
    ...references.issues(player.known_spells || []),
    ...references.issues(player.prepared_spells || []),
    ...[...selected].filter(name => options && !availableSpellNames.includes(name))
      .map(name => `「${name}」已保留，但目前不在可准备列表中，请先核实。`),
  ])]
  const identityBlocked = options === null || optionsFailed || identityIssues.length > 0
  const shownSpells = [...new Set([...availableSpellNames, ...selected])]

  const toggle = (spell) => setSelected(prev => {
    if (knownCasterLocked || preparationBlocked || saving || pendingCommand) return prev
    const next = new Set(prev)
    if (next.has(spell)) next.delete(spell)
    else if (next.size < maxPrepared) next.add(spell)
    return next
  })

  return (
    <Overlay onClose={onClose}>
      <div className="prepare-modal-head">
        <div>
          <h3>
            <BookIcon size={18} color="var(--amethyst-light)" /> 准备法术
          </h3>
          <p>
            上限 {selected.size}/{maxPrepared}
          </p>
        </div>
        <button
          aria-label="关闭准备法术"
          onClick={onClose}
          type="button"
        >
          ×
        </button>
      </div>

      <div className="prepare-status" role="status" aria-live="polite">
        <span>{typeLabel}</span>
        <strong>{selected.size}/{maxPrepared}</strong>
        <b>{availableSpellNames.length} 个可选法术</b>
        {knownCasterLocked && <em>已知施法者无需每日准备</em>}
      </div>
      <p>{preparationBlocked ? player.preparation.reason : '完成长休后更换每日法术；准备时间为所选法术环级合计的分钟数，期间世界仍会推进。'}</p>
      {error && <p role="alert">{error}</p>}
      {optionsFailed && <p role="alert">法术资料读取失败，请关闭后重新打开。</p>}
      {identityIssues.length > 0 && <p role="alert" className="spell-identity-notice">{identityIssues.join(' ')}</p>}
      <CharacterCommandRecovery characterId={player.id} onRecovered={onRecovered} onError={setError} />

      <GrantedSubclassSpells spells={domainSpells} />
      <div className="prepare-spell-list" aria-label="可准备法术列表" aria-live="polite">
        {shownSpells.map(spell => {
          const selectedSpell = selected.has(spell)
          const canSelect = selectedSpell || selected.size < maxPrepared
          return (
            <button
              key={spell}
              onClick={() => toggle(spell)}
              disabled={identityBlocked || knownCasterLocked || preparationBlocked || saving || pendingCommand || !canSelect}
              aria-pressed={selectedSpell}
              className={`btn-fantasy prepare-spell-option ${selectedSpell ? 'selected' : ''} ${!canSelect ? 'capped' : ''}`}
            >
              <span>{selectedSpell ? '\u2713 ' : ''}{spell}</span>
              <RuleSupportNote support={options?.rules_support?.spells?.[spell]} expanded={selectedSpell} />
            </button>
          )
        })}
        {availableSpellNames.length === 0 && (
          <p className="prepare-empty">
            暂无可准备法术
          </p>
        )}
      </div>

      <div className="prepare-modal-actions" role="group" aria-label="准备法术操作">
        <button
          aria-label="保存准备法术"
          className="btn-gold"
          disabled={identityBlocked || preparationBlocked || saving || Boolean(pendingCommand)}
          onClick={async () => {
            if (savingRef.current) return
            savingRef.current = true
            setSaving(true)
            setError('')
            try { await onSave(knownCasterLocked ? availableSpellNames : [...selected]) }
            catch (failure) { setError(failure.message) }
            finally { savingRef.current = false; setSaving(false) }
          }}
        >
          确认（{selected.size}/{maxPrepared}）
        </button>
        <button className="btn-fantasy" onClick={onClose} aria-label="取消准备法术">取消</button>
      </div>
    </Overlay>
  )
}
