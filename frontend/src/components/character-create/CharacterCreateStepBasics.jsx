import React from 'react'
import PactTomeChoices from '../PactTomeChoices'
import CharacterCreateStepBasicsIdentity from './CharacterCreateStepBasicsIdentity'
import CharacterCreateStepBasicsFeatures from './CharacterCreateStepBasicsFeatures'
import CharacterCreateStepBasicsDetails from './CharacterCreateStepBasicsDetails'
import RacialCantripChoice from '../RacialCantripChoice'
import CharacterAppearanceEditor from '../CharacterAppearanceEditor'

export default function CharacterCreateStepBasics({ ctx }) {
  return (
    <div className="step-pane">
      <div className="step-title">✧ 第一章 · 身世与血脉 ✧</div>
      <div className="step-sub">姓名决定传说，血脉决定起点，职业决定道路。</div>
      <CharacterCreateStepBasicsIdentity ctx={ctx} />
      <PactTomeChoices plan={ctx.tomePlan} disabled={ctx.saving}
        onChange={tome_cantrips => ctx.setForm(prev => ({ ...prev, tome_cantrips }))} />
      {ctx.racialCantripPlan?.active && <RacialCantripChoice options={ctx.racialCantripPlan.options}
        value={ctx.form.racial_cantrip || ''} disabled={ctx.saving}
        onChange={racial_cantrip => ctx.setForm(prev => ({ ...prev, racial_cantrip }))} />}
      <CharacterAppearanceEditor value={ctx.form} onChange={ctx.setForm} disabled={ctx.saving} onBusyChange={ctx.setAppearanceBusy} backstory={ctx.narrative?.backstory} />
      <CharacterCreateStepBasicsFeatures ctx={ctx} />
      <CharacterCreateStepBasicsDetails ctx={ctx} />
    </div>
  )
}
