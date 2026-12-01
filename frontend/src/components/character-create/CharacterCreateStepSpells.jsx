import React from 'react'
import CharacterCreateStepSpellsHeader from './CharacterCreateStepSpellsHeader'
import CharacterCreateStepSpellsCantrips from './CharacterCreateStepSpellsCantrips'
import CharacterCreateStepSpellsKnown from './CharacterCreateStepSpellsKnown'
import ThirdCasterSpellChoices from '../ThirdCasterSpellChoices'
import MagicalSecretsChoices from '../MagicalSecretsChoices'
import IllusionCantripChoice from '../IllusionCantripChoice'
import GrantedSubclassSpells from '../GrantedSubclassSpells'
import { subclassSpellDetailsForLevel } from '../../utils/characterCreate'

export default function CharacterCreateStepSpells({ ctx }) {
  const {
    classEnKey,
    classInfo,
    options,
    isSpellcaster,
    cantripCount,
    spellCount,
    availableCantrips,
    availableSpells,
    chosenCantrips,
    chosenSpells,
    toggleCantrip,
    toggleSpell,
  } = ctx

  if (!isSpellcaster) return null
  const subclassSpells = subclassSpellDetailsForLevel(options, ctx.form?.subclass, Number(ctx.form?.level) || 1)
  const domainSpells = classEnKey === 'Cleric' ? subclassSpells.filter(spell => spell.always_prepared) : []
  const rangerSpells = classEnKey === 'Ranger' ? subclassSpells.filter(spell => spell.bonus_known) : []

  return (
    <div className="step-pane">
      <div className="step-title">✧ 第五章 · 秘术与祷言 ✧</div>
      {[...chosenCantrips.filter(name => !availableCantrips.includes(name)), ...chosenSpells.filter(name => !availableSpells.includes(name))].map(name =>
        <p role="alert" key={name}>当前选择的【{name}】已不在可选列表，请移除后重新选择。
          <button type="button" className="btn-ghost" onClick={() => chosenCantrips.includes(name) ? toggleCantrip(name) : toggleSpell(name)}>移除{name}</button>
        </p>)}
      <CharacterCreateStepSpellsHeader
        classEnKey={classEnKey}
        classInfo={classInfo}
        options={options}
      />
      <CharacterCreateStepSpellsCantrips
        supportCatalog={options.rules_support?.spells}
        cantripCount={cantripCount}
        chosenCantrips={chosenCantrips}
        availableCantrips={availableCantrips}
        toggleCantrip={toggleCantrip}
      />
      <GrantedSubclassSpells spells={domainSpells} />
      <GrantedSubclassSpells spells={rangerSpells} label="子职业额外已知法术" />
      <CharacterCreateStepSpellsKnown
        supportCatalog={options.rules_support?.spells}
        spellCount={spellCount}
        initialPreparation={ctx.initialPreparation}
        chosenSpells={chosenSpells}
        availableSpells={availableSpells}
        toggleSpell={toggleSpell}
      />
      <ThirdCasterSpellChoices plan={ctx.thirdCaster} details={ctx.thirdCasterDetails} spells={chosenSpells}
        value={ctx.form?.unrestricted_spells} onChange={unrestricted_spells => ctx.setForm(form => ({ ...form, unrestricted_spells }))} />
      <IllusionCantripChoice plan={ctx.illusionPlan} disabled={ctx.saving}
        onChange={illusion_cantrip => ctx.setForm(form => ({ ...form, illusion_cantrip }))} />
      <MagicalSecretsChoices plan={ctx.secretsPlan} disabled={ctx.saving}
        onChange={magical_secrets => ctx.setForm(form => ({ ...form, magical_secrets }))} />
    </div>
  )
}
