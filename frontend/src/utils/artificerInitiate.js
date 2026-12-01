import { spellSourceAllowed } from './spellSources'

export const ARTIFICER_INITIATE = 'Artificer Initiate'
export const ARTIFICER_INITIATE_FREE = 'artificer_initiate'
export const ARTIFICER_INITIATE_SLOT = 'artificer_initiate_slot'
export const ARTIFICER_INITIATE_USES = 'artificer_initiate_spell_uses_remaining'

export function isArtificerInitiate(feat) {
  return ['artificer initiate', '奇械师入门'].includes(String(feat?.name || feat || '').trim().toLowerCase())
}

export function artificerInitiateSpellNames(feats = []) {
  const feat = (feats || []).find(isArtificerInitiate)
  return feat?.cantrip && feat?.spell && feat?.tool ? [feat.cantrip, feat.spell] : []
}

export function artificerInitiateOptions(options = {}, identities = {}, policy) {
  const allowed = choice => spellSourceAllowed(choice.name, identities, policy)
  return { ...options, cantrips: (options.cantrips || []).filter(allowed), spells: (options.spells || []).filter(allowed) }
}

export function artificerInitiateChoiceError(value = {}, options = {}) {
  if (!(options.cantrips || []).some(choice => choice.name === value.cantrip)
    || !(options.spells || []).some(choice => choice.name === value.spell)
    || !Object.hasOwn(options.tools || {}, value.tool)) {
    return '奇械师入门需要选择一个戏法、一个一环法术和一种工匠工具。'
  }
  return ''
}
