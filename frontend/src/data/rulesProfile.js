export function defaultRulesProfile() {
  return {
    ruleset_id: 'dnd5e-2014',
    version: 1,
    house_rules: { ability_check_critical_outcomes: false },
    spell_sources: { rules_version: '5e_2014', scope: 'wizard_0_4', allowed_books: ['PHB2014', 'XGE'] },
  }
}
