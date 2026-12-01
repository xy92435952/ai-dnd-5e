import { describe, expect, it } from 'vitest'
import {
  ABILITY_KEYS,
  POINT_BUY_TOTAL,
  SCORE_COSTS,
  STANDARD_ARRAY,
  applyRacialBonuses,
  buildCharacterCreateModel,
  buildStartingSpellOptions,
  buildStandardScores,
  featRequiresMagicInitiateChoices,
  featRequiresAbilityChoice,
  formatHitDieLabel,
  getClassEnKey,
  getFeatPrerequisiteFailure,
  getFeatSelectionFailure,
  getHitDieValue,
  getRaceEnKey,
  normalizeFeatAbility,
  normalizeCharacterOptions,
  pruneUnavailableChoices,
} from '../characterCreate'

const MAGIC_INITIATE_OPTIONS = {
  Wizard: {
    cantrips: [
      { name: 'Mage Hand', name_en: 'Mage Hand' },
      { name: 'Light', name_en: 'Light' },
    ],
    spells: [
      { name: 'Shield', name_en: 'Shield' },
      { name: 'Magic Missile', name_en: 'Magic Missile' },
    ],
  },
  Cleric: {
    cantrips: [
      { name: 'Guidance', name_en: 'Guidance' },
      { name: 'Sacred Flame', name_en: 'Sacred Flame' },
    ],
    spells: [
      { name: 'Bless', name_en: 'Bless' },
    ],
  },
}

function makeOptions(overrides = {}) {
  return normalizeCharacterOptions({
    races: ['人类'],
    classes: ['战士'],
    backgrounds: ['士兵'],
    alignments: ['中立善良'],
    racial_bonuses: {
      Human: { str: 1, wis: 1 },
    },
    class_skill_choices: {
      Fighter: { count: 2, options: ['运动', '察觉'] },
    },
    class_save_proficiencies: {
      Fighter: ['str', 'con'],
    },
    all_skills: ['运动', '察觉', '洞察'],
    class_cantrips: {},
    class_spells: {},
    starting_cantrips_count: {},
    starting_spells_count: {},
    spellcaster_classes: [],
    fighting_style_classes: {
      Fighter: { level: 1, styles: ['Defense'] },
    },
    starting_equipment: {
      Fighter: [{ label: '默认方案', items: [] }],
    },
    background_features: {},
    racial_languages: {
      人类: { fixed: ['Common'], bonus: 1 },
    },
    all_languages: ['Common', 'Elvish'],
    feats: {},
    asi_levels: [4, 8, 12, 16, 19],
    ...overrides,
  })
}

function makeForm(overrides = {}) {
  return {
    name: '阿尔法',
    race: '人类',
    char_class: '战士',
    subclass: '',
    level: 4,
    background: '士兵',
    alignment: '中立善良',
    multiclassEnabled: false,
    multiclass_class: '',
    multiclass_level: 1,
    ...overrides,
  }
}

function makeScores(overrides = {}) {
  return {
    str: 8,
    dex: 8,
    con: 8,
    int: 8,
    wis: 8,
    cha: 8,
    ...overrides,
  }
}

describe('characterCreate helpers', () => {
  it('requires an Artificer tool choice and treats initial preparation as a capacity', () => {
    const input = {
      form: makeForm({ char_class: '奇械师', level: 1 }), scoreMethod: 'pointbuy',
      scores: makeScores({ int: 15 }), chosenSkills: [], chosenCantrips: ['修复术', '法师之手'],
      chosenSpells: ['易容术'], chosenFeats: [],
      options: makeOptions({
        spellcaster_classes: ['Artificer'], artificer_tool_choices: { smith: '铁匠工具' },
        class_cantrips: { Artificer: ['修复术', '法师之手'] },
        class_spell_details: { Artificer: [
          { name: '易容术', level: 1 }, { name: '侦测魔法', level: 1 }, { name: '隐形术', level: 2 },
        ] },
        starting_spell_progression: { Artificer: { 1: { cantrips: 2 } } },
      }),
    }
    let model = buildCharacterCreateModel(input)
    expect(model.step1Valid).toBe(false)
    input.form.artificer_tool = 'smith'
    model = buildCharacterCreateModel(input)
    expect(model.step1Valid).toBe(true)
    expect(model.step4Valid).toBe(true)
    expect(model.spellCount).toBe(2)
    expect(model.availableSpells).toEqual(['易容术', '侦测魔法'])
    input.scores.int = 8
    input.chosenSpells.push('侦测魔法')
    expect(buildCharacterCreateModel(input).step4Valid).toBe(false)
  })

  it('normalizes legacy option keys for racial bonuses', () => {
    const opts = normalizeCharacterOptions({
      racial_bonuses: { Human: { str: 1 } },
    })

    expect(opts.racial_bonuses.Human).toEqual({ str: 1 })
    expect(opts.racial_ability_bonuses.Human).toEqual({ str: 1 })
  })

  it('buildStandardScores maps assigned indices to the standard array', () => {
    const assigned = { str: 0, dex: 1, con: 2, int: 3, wis: 4, cha: 5 }
    expect(buildStandardScores(assigned)).toEqual({
      str: STANDARD_ARRAY[0],
      dex: STANDARD_ARRAY[1],
      con: STANDARD_ARRAY[2],
      int: STANDARD_ARRAY[3],
      wis: STANDARD_ARRAY[4],
      cha: STANDARD_ARRAY[5],
    })
  })

  it('applyRacialBonuses adds bonuses without mutating the base scores', () => {
    const base = makeScores()
    const out = applyRacialBonuses(base, { str: 2, wis: 1 })

    expect(out.str).toBe(10)
    expect(out.wis).toBe(9)
    expect(base.str).toBe(8)
  })

  it('resolves zh/en class and race keys', () => {
    expect(getClassEnKey('战士')).toBe('Fighter')
    expect(getRaceEnKey('人类')).toBe('Human')
  })

  it('reports feat prerequisite failures from current creation choices', () => {
    expect(getFeatPrerequisiteFailure({
      name: 'Ritual Caster',
      prereq: 'Intelligence or Wisdom 13',
    }, {
      abilityScores: makeScores({ int: 12, wis: 12 }),
    })).toBe('Requires INT or WIS 13+')

    expect(getFeatPrerequisiteFailure({
      name: 'Ritual Caster',
      prereq: 'Intelligence or Wisdom 13',
    }, {
      abilityScores: makeScores({ int: 13, wis: 8 }),
    })).toBe('')

    expect(getFeatPrerequisiteFailure({
      name: 'War Caster',
      prereq: 'Spellcasting',
    }, {
      abilityScores: makeScores({ int: 13 }),
      isSpellcaster: false,
    })).toBe('Requires spellcasting')
  })

  it('requires an ability choice for Resilient selections', () => {
    expect(featRequiresAbilityChoice({ name: 'Resilient' })).toBe(true)
    expect(normalizeFeatAbility('Dexterity')).toBe('dex')
    expect(getFeatSelectionFailure({
      name: 'Resilient',
      prereq: 'Choose one ability',
    }, {
      abilityScores: makeScores({ dex: 13 }),
    })).toBe('Choose one ability')
    expect(getFeatSelectionFailure({
      name: 'Resilient',
      ability: 'wis',
      prereq: 'Choose one ability',
    }, {
      abilityScores: makeScores({ wis: 13 }),
    })).toBe('')
  })

  it('requires complete Magic Initiate spell choices from one class list', () => {
    expect(featRequiresMagicInitiateChoices({ name: 'Magic Initiate' })).toBe(true)
    expect(getFeatSelectionFailure({
      name: 'Magic Initiate',
    }, {
      magicInitiateSpellOptions: MAGIC_INITIATE_OPTIONS,
    })).toBe('Choose spellcasting class')
    expect(getFeatSelectionFailure({
      name: 'Magic Initiate',
      spellcasting_class: 'Wizard',
      cantrips: ['Mage Hand', 'Mage Hand'],
      spell: 'Shield',
    }, {
      magicInitiateSpellOptions: MAGIC_INITIATE_OPTIONS,
    })).toBe('Choose two different cantrips')
    expect(getFeatSelectionFailure({
      name: 'Magic Initiate',
      spellcasting_class: 'Wizard',
      cantrips: ['Mage Hand', 'Guidance'],
      spell: 'Shield',
    }, {
      magicInitiateSpellOptions: MAGIC_INITIATE_OPTIONS,
    })).toBe('Choose cantrips from that class')
    expect(getFeatSelectionFailure({
      name: 'Magic Initiate',
      spellcasting_class: 'Wizard',
      cantrips: ['Mage Hand', 'Light'],
      spell: 'Bless',
    }, {
      magicInitiateSpellOptions: MAGIC_INITIATE_OPTIONS,
    })).toBe('Choose a spell from that class')
    expect(getFeatSelectionFailure({
      name: 'Magic Initiate',
      spellcasting_class: 'Wizard',
      cantrips: ['Mage Hand', 'Light'],
      spell: 'Shield',
    }, {
      magicInitiateSpellOptions: MAGIC_INITIATE_OPTIONS,
    })).toBe('')
  })

  it('parses and formats hit dice from SRD class metadata', () => {
    expect(getHitDieValue('d10')).toBe(10)
    expect(getHitDieValue(12)).toBe(12)
    expect(getHitDieValue('bad', 8)).toBe(8)
    expect(formatHitDieLabel('d10')).toBe('d10')
    expect(formatHitDieLabel(6)).toBe('d6')
  })

  it('builds the expected derived state for a level 4 fighter', () => {
    const options = makeOptions()
    const form = makeForm()
    const model = buildCharacterCreateModel({
      form,
      options,
      scoreMethod: 'pointbuy',
      scores: makeScores(),
      standardAssigned: {},
      chosenSkills: ['运动', '察觉'],
      chosenCantrips: [],
      chosenSpells: [],
      chosenFeats: [],
      isMultiplayerCreate: false,
    })

    expect(model.classEnKey).toBe('Fighter')
    expect(model.raceEnKey).toBe('Human')
    expect(model.pointsSpent).toBe(0)
    expect(model.pointsLeft).toBe(POINT_BUY_TOTAL)
    expect(model.baseScores).toEqual(makeScores())
    expect(model.finalScores.str).toBe(9)
    expect(model.finalScores.wis).toBe(9)
    expect(model.saveProfs).toEqual(['str', 'con'])
    expect(model.skillConfig.count).toBe(2)
    expect(model.isSpellcaster).toBe(false)
    expect(model.hasFightingStyle).toBe(true)
    expect(model.needsASI).toBe(true)
    expect(model.asiCount).toBe(1)
    expect(model.partyStep).toBe(6)
    expect(model.styleStep).toBe(7)
    expect(model.steps).toEqual([
      '基础信息',
      '能力值',
      '技能熟练',
      '装备选择',
      '专长/属性提升',
      '确认队伍',
      'DM风格',
    ])
    expect(model.step1Valid).toBe(true)
    expect(model.step2Valid).toBe(true)
    expect(model.step3Valid).toBe(true)
    expect(model.step4Valid).toBe(true)
    expect(model.stepFeatValid).toBe(true)
    expect(model.showSubclass).toBe(true)
  })

  it('marks the feat step invalid when Resilient is missing its ability choice', () => {
    const options = makeOptions({
      feats: {
        Resilient: { prereq: 'Choose one ability', desc: 'Ability +1 and save proficiency' },
      },
    })
    const basePayload = {
      form: makeForm(),
      options,
      scoreMethod: 'pointbuy',
      scores: makeScores({ dex: 13 }),
      standardAssigned: {},
      chosenSkills: ['杩愬姩', '瀵熻'],
      chosenCantrips: [],
      chosenSpells: [],
      isMultiplayerCreate: false,
    }

    expect(buildCharacterCreateModel({
      ...basePayload,
      chosenFeats: [{ name: 'Resilient' }],
    }).stepFeatValid).toBe(false)
    expect(buildCharacterCreateModel({
      ...basePayload,
      chosenFeats: [{ name: 'Resilient', ability: 'dex' }],
    }).stepFeatValid).toBe(true)
  })

  it('marks the feat step invalid until Magic Initiate subchoices are complete and legal', () => {
    const options = makeOptions({
      feats: {
        'Magic Initiate': { desc: 'Learn two cantrips and one 1st-level spell' },
      },
      magic_initiate_spell_options: MAGIC_INITIATE_OPTIONS,
    })
    const basePayload = {
      form: makeForm(),
      options,
      scoreMethod: 'pointbuy',
      scores: makeScores({ dex: 13 }),
      standardAssigned: {},
      chosenSkills: ['Athletics', 'Perception'],
      chosenCantrips: [],
      chosenSpells: [],
      isMultiplayerCreate: false,
    }

    expect(buildCharacterCreateModel({
      ...basePayload,
      chosenFeats: [{ name: 'Magic Initiate' }],
    }).stepFeatValid).toBe(false)
    expect(buildCharacterCreateModel({
      ...basePayload,
      chosenFeats: [{
        name: 'Magic Initiate',
        spellcasting_class: 'Wizard',
        cantrips: ['Mage Hand', 'Guidance'],
        spell: 'Shield',
      }],
    }).stepFeatValid).toBe(false)
    expect(buildCharacterCreateModel({
      ...basePayload,
      chosenFeats: [{
        name: 'Magic Initiate',
        spellcasting_class: 'Wizard',
        cantrips: ['Mage Hand', 'Light'],
        spell: 'Shield',
      }],
    }).stepFeatValid).toBe(true)
  })

  it('keeps Ranger automatic spells outside the starting choices', () => {
    const disguise = { name: 'Disguise Self', level: 1, bonus_known: true }
    const cure = { name: 'Cure Wounds', level: 1 }
    const options = {
      class_spell_details: { Ranger: [cure] },
      subclass_bonus_spell_details: { 'Gloom Stalker': { 3: [disguise] } },
    }
    expect(buildStartingSpellOptions(options, 'Ranger', 'Gloom Stalker', 3)).toEqual(['Cure Wounds'])
    expect(buildStartingSpellOptions(options, 'Wizard', 'Gloom Stalker', 3)).toEqual([])
  })

  it('keeps automatic domain grants out of starting selections, including class-list overlaps', () => {
    const bless = { name: 'Bless', level: 1 }
    const cure = { name: 'Cure Wounds', level: 1 }
    const ward = { name: 'Warding Bond', level: 2, always_prepared: true }
    const options = {
      class_spell_details: { Cleric: [bless, cure, ward] },
      subclass_bonus_spell_details: { 'Life Domain': {
        1: [{ ...bless, always_prepared: true }],
        3: [ward],
      } },
    }
    expect(buildStartingSpellOptions(options, 'Cleric', 'Life', 3)).toEqual(['Cure Wounds'])
    expect(buildStartingSpellOptions(options, 'Cleric', 'Life', 1)).toEqual(['Cure Wounds'])
  })

  it('merges current-level subclass expanded spells into starting spell choices', () => {
    const options = makeOptions({
      spellcaster_classes: ['Warlock'],
      starting_cantrips_count: { Warlock: 2 },
      starting_spells_count: { Warlock: 2 },
      class_cantrips: { Warlock: ['Eldritch Blast', 'Mage Hand'] },
      class_spell_details: {
        Warlock: [
          { name: 'Hex', level: 1 },
          { name: 'Armor of Agathys', level: 1 },
          { name: 'Misty Step', level: 2 },
        ],
      },
      subclass_bonus_spell_details: {
        'The Fiend': {
          1: [
            { name: 'Burning Hands', level: 1 },
            { name: 'Command', level: 1 },
          ],
          3: [{ name: 'Scorching Ray', level: 2 }],
        },
      },
    })
    const model = buildCharacterCreateModel({
      form: makeForm({
        char_class: 'Warlock',
        subclass: 'Fiend',
        level: 1,
      }),
      options,
      scoreMethod: 'pointbuy',
      scores: makeScores(),
      standardAssigned: {},
      chosenSkills: [],
      chosenCantrips: ['Eldritch Blast', 'Mage Hand'],
      chosenSpells: ['Hex', 'Command'],
      isMultiplayerCreate: false,
    })

    expect(model.availableSpells).toEqual([
      'Hex',
      'Armor of Agathys',
      'Burning Hands',
      'Command',
    ])
    expect(model.availableSpells).not.toContain('Scorching Ray')
    expect(model.availableSpells).not.toContain('Misty Step')
    expect(model.step4Valid).toBe(true)
  })

  it('rejects and prunes stale starting spell choices after subclass options change', () => {
    const options = makeOptions({
      spellcaster_classes: ['Warlock'],
      starting_cantrips_count: { Warlock: 2 },
      starting_spells_count: { Warlock: 2 },
      class_cantrips: { Warlock: ['Eldritch Blast', 'Mage Hand'] },
      class_spell_details: {
        Warlock: [
          { name: 'Hex', level: 1 },
          { name: 'Armor of Agathys', level: 1 },
        ],
      },
      subclass_bonus_spell_details: {
        'The Fiend': {
          1: [{ name: 'Command', level: 1 }],
        },
        'The Great Old One': {
          1: [{ name: 'Dissonant Whispers', level: 1 }],
        },
      },
    })

    const model = buildCharacterCreateModel({
      form: makeForm({
        char_class: 'Warlock',
        subclass: 'Great Old One',
        level: 1,
      }),
      options,
      scoreMethod: 'pointbuy',
      scores: makeScores(),
      standardAssigned: {},
      chosenSkills: [],
      chosenCantrips: ['Eldritch Blast', 'Mage Hand'],
      chosenSpells: ['Hex', 'Command'],
      isMultiplayerCreate: false,
    })

    expect(model.availableSpells).toEqual(['Hex', 'Armor of Agathys', 'Dissonant Whispers'])
    expect(model.step4Valid).toBe(false)
    expect(pruneUnavailableChoices(['Hex', 'Command', 'Hex', 'Armor of Agathys'], model.availableSpells, 2)).toEqual([
      'Hex',
      'Armor of Agathys',
    ])
  })
})
