const READY_SPELL_CONCENTRATION_PREFIXES = ['准备法术: ', '准备法术：', 'Ready Spell: ']

export function formatConcentrationLabel(value) {
  const text = String(value || '').trim()
  if (!text) return ''
  const prefix = READY_SPELL_CONCENTRATION_PREFIXES.find(item => text.startsWith(item))
  if (!prefix) return text
  const spellName = text.slice(prefix.length).trim()
  return spellName ? `准备法术 ${spellName}` : '准备法术'
}
