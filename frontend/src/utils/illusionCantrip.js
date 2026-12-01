import { spellReferencesForOptions } from './spellReferences'
import { spellSourceAllowed } from './spellSources'

const MINOR_ILLUSION = '5e_2014:spell:minor-illusion'

export function illusionCantripPlan(character, options = {}, draft, { cantrips = [], feats = [], policy } = {}) {
  const active = ['Wizard', '法师'].includes(character?.char_class)
    && character?.subclass?.trim().toLowerCase() === 'illusion' && character.level >= 2
  if (!active) return { active: false, valid: true }
  const view = character.derived?.illusion_cantrip
  if (view?.selected) return { active: true, valid: true, learned: view.selected }
  if (view?.error) return { active: true, valid: false, error: view.error }

  const optionsData = options || {}
  const references = spellReferencesForOptions(optionsData, character)
  const identity = name => references.resolve(name)?.id || name
  const known = new Set([
    ...(view?.known_cantrip_ids || []), ...(character.cantrips || []), ...cantrips,
    character.racial_cantrip_learning?.selected?.spell_id, character.racial_cantrip,
    ...[...(character.feats || []), ...feats].flatMap(feat => ['Magic Initiate', '魔法学徒'].includes(feat?.name) ? feat.cantrips || [] : []),
  ].filter(Boolean).map(identity))
  const needsChoice = known.has(MINOR_ILLUSION) || view?.needs_choice === true
  const choices = (optionsData.class_cantrips?.Wizard || []).filter(name => {
    const id = references.resolve(name)?.id
    return id && !known.has(id) && id !== MINOR_ILLUSION
      && spellSourceAllowed(name, optionsData.spell_source_catalog, policy || character.spell_source_policy)
  })
  const selected = needsChoice && choices.includes(draft) ? draft : ''
  return { active: true, needsChoice, choices, selected, valid: !needsChoice || Boolean(selected) }
}
