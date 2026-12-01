import React from 'react'
import RuleSupportNote from '../RuleSupportNote'

export default function CharacterCreateStepSpellsKnown({
  spellCount, chosenSpells, availableSpells, toggleSpell, supportCatalog = {}, initialPreparation = false,
}) {
  if (spellCount <= 0) return null

  return (
    <section className="spell-choice-section" aria-label={initialPreparation ? '初始准备法术选择' : 'Known spell choices'}>
      <div className="spell-section-title">
        <span className="t spell-choice-title-known">{initialPreparation ? '初始准备法术' : '已知法术'}</span>
        <span
          className="count spell-choice-count"
          data-complete={(initialPreparation ? chosenSpells.length <= spellCount : chosenSpells.length === spellCount) ? 'true' : 'false'}
        >
          {chosenSpells.length}/{spellCount}
        </span>
      </div>
      <div className="spell-grid" role="list" aria-label={initialPreparation ? '可选初始准备法术' : 'Known spell options'}>
        {availableSpells.map(name => {
          const sel = chosenSpells.includes(name)
          const dis = !sel && chosenSpells.length >= spellCount
          return (
            <button
              key={name}
              type="button"
              disabled={dis}
              onClick={() => toggleSpell(name)}
              className={`spell-card lv1${sel ? ' sel' : ''}${dis ? ' dis' : ''}`}
              data-selected={sel ? 'true' : 'false'}
              role="listitem"
              aria-label={initialPreparation ? `准备法术 ${name}` : `Known spell ${name}`}
            >
              <span className="sp-icon">{sel ? '\u2713' : '○'}</span>
              <span className="sp-name">{name}</span>
              <RuleSupportNote support={supportCatalog[name]} expanded={sel && !initialPreparation} />
            </button>
          )
        })}
      </div>
    </section>
  )
}
