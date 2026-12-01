const priorities = {
  Artificer: ['int', 'con', 'dex', 'wis', 'cha', 'str'],
  Fighter: ['str', 'con', 'dex', 'wis', 'cha', 'int'], Barbarian: ['str', 'con', 'dex', 'wis', 'cha', 'int'],
  Paladin: ['str', 'cha', 'con', 'wis', 'dex', 'int'], Ranger: ['dex', 'wis', 'con', 'str', 'int', 'cha'],
  Rogue: ['dex', 'con', 'int', 'wis', 'cha', 'str'], Monk: ['dex', 'wis', 'con', 'str', 'int', 'cha'],
  Wizard: ['int', 'dex', 'con', 'wis', 'cha', 'str'], Cleric: ['wis', 'con', 'str', 'cha', 'dex', 'int'],
  Druid: ['wis', 'con', 'dex', 'int', 'cha', 'str'], Bard: ['cha', 'dex', 'con', 'wis', 'int', 'str'],
  Sorcerer: ['cha', 'con', 'dex', 'wis', 'int', 'str'], Warlock: ['cha', 'con', 'dex', 'wis', 'int', 'str'],
}

export function recommendedStandardArray(classKey) {
  const order = priorities[classKey]
  return order ? Object.fromEntries(order.map((ability, index) => [ability, index])) : null
}

export function creationStepIssues({ form, model, chosenSkills, chosenCantrips, chosenSpells }) {
  const issues = {}
  issues[1] = [!form.name.trim() && '填写英雄姓名', !form.race && '选择种族', !form.char_class && '选择职业',
    model.racialCantripPlan?.active && !model.racialCantripPlan.valid && '选择一个高等精灵种族戏法',
    model.tomePlan?.active && !model.tomePlan.valid && '选择三个不同的书契戏法',
    model.metamagicPlan?.capacity && !model.metamagicPlan.valid && `选满 ${model.metamagicPlan.capacity} 项不同超魔`,
    model.artificerToolValid === false && '选择一项额外工匠工具熟练',
    form.multiclassEnabled && !form.multiclass_class && '选择兼职职业'].filter(Boolean)
  issues[2] = [!model.step2Valid && '为六项能力各分配一个标准数组数值',
    form.multiclassEnabled && !model.multiReqMet && '能力值尚未满足兼职条件'].filter(Boolean)
  issues[3] = model.step3Valid ? [] : [`选择 ${model.skillConfig.count} 项职业技能，当前 ${chosenSkills.length} 项`]
  issues[4] = []
  if (model.spellStep > 0) issues[model.spellStep] = model.step4Valid ? []
    : [`完成法术选择：戏法 ${chosenCantrips.length}/${model.cantripCount}，法术 ${chosenSpells.length}/${model.spellCount}`]
  if (model.spellStep > 0 && model.spellSelectionError) issues[model.spellStep].push(model.spellSelectionError)
  if (model.spellStep > 0 && model.illusionPlan?.active && !model.illusionPlan.valid) {
    issues[model.spellStep].push('为精通次级幻影选择一项额外法师戏法')
  }
  if (model.featStep > 0) issues[model.featStep] = model.stepFeatValid ? [] : ['补全所选专长的能力或法术选项，并满足先决条件']
  return issues
}
