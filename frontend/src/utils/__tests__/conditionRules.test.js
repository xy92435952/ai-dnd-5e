import { describe, expect, it } from 'vitest'
import {
  buildConditionImpactTags,
  buildConditionFrightenedMoveBlockedReason,
  buildConditionSummaries,
  formatConditionLabel,
  formatConditionWithDuration,
  getEndOfTurnRepeatSaveConditions,
} from '../conditionRules'

describe('buildConditionSummaries', () => {
  it('shows the Shield AC bonus and caster-start expiry as a beneficial effect', () => {
    const durations = { shield_spell: { rounds: 1, expires_on: 'turn_start', spell_level: 4 } }
    const [summary] = buildConditionSummaries(['shield_spell'], durations)
    expect(summary).toMatchObject({ label: '护盾术', tone: 'buff' })
    expect(summary.summary).toContain('AC +5')
    expect(summary.summary).toContain('施法者下一回合开始')
    expect(summary.title).not.toContain('1 轮')
    expect(formatConditionWithDuration('shield_spell', durations)).toBe('护盾术')
    expect(buildConditionImpactTags(['shield_spell'], durations)[0]).toMatchObject({ label: 'AC +5', tone: 'good' })
  })
  it('shows the retained Shield deadline in rule summaries, AC tags, and the character sheet', () => {
    const durations = { shield_spell: { rounds: 1, expires_on: 'turn_start', shield_world_expires_at_tick: 2 } }
    const expiry = '游戏时间再推进 6 秒或施法者下一回合开始'
    const [summary] = buildConditionSummaries(['shield_spell'], durations)
    expect(summary.summary).toContain(expiry)
    expect(summary.summary).toContain('免疫魔法飞弹伤害')
    expect(formatConditionWithDuration('shield_spell', durations)).toBe(`护盾术（${expiry}时结束）`)
    expect(buildConditionImpactTags(['shield_spell'], durations)[0]).toMatchObject({
      label: 'AC +5', title: expect.stringContaining(summary.summary), tone: 'good',
    })
    expect(buildConditionSummaries([], durations)).toEqual([])
  })
  it('explains the original caster poison deadline without replacing its disadvantages', () => {
    const durations = { poisoned: { clock: 'caster_turn', expires_on: 'caster_turn_end' } }
    expect(buildConditionSummaries(['poisoned'], durations)[0].summary).toContain('原施法者下一回合结束')
    expect(buildConditionImpactTags(['poisoned'], durations)).toEqual(buildConditionImpactTags(['poisoned'], {}))
    expect(getEndOfTurnRepeatSaveConditions(['poisoned'], durations)).toEqual([])
  })
  it('keeps the poison world deadline independent of a newly entered combat', () => {
    const durations = { poisoned: { clock: 'caster_turn', expires_on: 'world_time', remaining_seconds: 6 } }
    const summary = buildConditionSummaries(['中毒'], durations)[0]
    expect(summary.summary).toContain('6 秒游戏时间')
    expect(summary.summary).toContain('时间未推进则保留')
    expect(summary.title).not.toContain('回合结束')
  })
  it('drops the healing prohibition when only the undead Chill rider remains', () => {
    const durations = { chill_touch: { prevents_healing: false, undead_attack_disadvantage: true,
      undead_expires_on: 'caster_turn_end', clock: 'caster_turn' } }
    const summary = buildConditionSummaries(['chill_touch'], durations)[0]
    expect(summary.label).toBe('冻寒之触')
    expect(summary.summary).toContain('下一回合结束')
    expect(summary.summary).not.toContain('无法恢复')
    expect(buildConditionImpactTags(['chill_touch'], durations).map(tag => tag.label)).not.toContain('禁疗')
  })
  it('explains independent world durations and target-start reaction expiry', () => {
    const durations = { chill_touch: { prevents_healing: true, undead_attack_disadvantage: false,
      healing_expires_on: 'world_time', healing_remaining_seconds: 6 },
      shocking_grasp: { expires_on: 'target_turn_start', clock: 'caster_turn' } }
    expect(buildConditionSummaries(['chill_touch'], durations)[0].summary).toContain('6 秒游戏时间')
    const summary = buildConditionSummaries(['shocking_grasp'], durations)[0]
    expect(summary.summary).toContain('自身下一回合开始')
    expect(summary.summary).not.toContain('施法者')
    expect(buildConditionImpactTags(['shocking_grasp'], durations)[0].label).toBe('不能反应')
  })
  it('explains Frost source-start expiry without presenting a target-round countdown', () => {
    const durations = { ray_of_frost: { expires_on: 'caster_turn_start', speed_reduction_ft: 10, clock: 'caster_turn' } }
    const [summary] = buildConditionSummaries(['ray_of_frost'], durations)
    expect(summary.label).toBe('霜能减速')
    expect(summary.summary).toContain('原施法者下一回合开始')
    expect(summary.title).not.toContain('1 轮')
    expect(formatConditionWithDuration('ray_of_frost', durations)).toBe('霜能减速')
    expect(buildConditionImpactTags(['ray_of_frost'], durations).map(tag => tag.label)).toContain('速度 −10 尺')
  })
  it('formats duration metadata without showing internal spell provenance', () => {
    const durations = { blessed: { duration_rounds: 7, source_id: 'private-caster', spell_name: 'Bless', spell_level: 4 } }
    expect(formatConditionWithDuration('blessed', durations)).toBe(formatConditionWithDuration('blessed', { blessed: 7 }))
    expect(formatConditionWithDuration('blessed', durations)).not.toContain('private-caster')
  })
  it('explains the next other-attacker opening and its source-start expiry', () => {
    const [summary] = buildConditionSummaries(['distracted'])
    expect(summary.label).toBe('破绽暴露')
    expect(summary.summary).toContain('施加者以外')
    expect(summary.summary).toContain('命中或未命中')
    expect(summary.summary).toContain('下一回合开始')
  })
  it('uses the latest active menacing source for approach restrictions', () => {
    const data = { conditions: ['frightened'], durations: { menacing_attack: {
      source_order: ['old', 'new'], sources: { old: { turn_ends: 1 }, new: { turn_ends: 1 } },
    } }, from: { x: 3, y: 0 }, entityPositions: { old: { x: 6, y: 0 }, new: { x: 0, y: 0 } } }
    expect(buildConditionFrightenedMoveBlockedReason({ ...data, to: { x: 2, y: 0 } })).toContain('不能主动靠近')
    expect(buildConditionFrightenedMoveBlockedReason({ ...data, to: { x: 4, y: 0 } })).toBe('')
    expect(buildConditionImpactTags(['frightened']).map(tag => tag.label)).toContain('视线内劣势')
  })
  it('explains goading without claiming forced movement or unconditional attack disadvantage', () => {
    const [summary] = buildConditionSummaries(['goaded'])
    expect(summary.label).toBe('受到挑衅')
    expect(summary.summary).toContain('法术攻击')
    expect(summary.summary).toContain('自由选择')
    expect(buildConditionImpactTags(['goaded']).map(tag => tag.label)).not.toContain('攻击劣势')
  })
  it('extracts end-of-turn repeat save metadata for Bardic prompts', () => {
    expect(getEndOfTurnRepeatSaveConditions(['blinded', 'poisoned'], {
      blinded: {
        repeat_save: 'end_of_turn',
        save_ability: 'con',
        save_dc: 15,
      },
      poisoned: 2,
    })).toEqual([
      expect.objectContaining({
        key: 'blinded',
        ability: 'con',
        dc: 15,
      }),
    ])
  })

  it('summarizes harmful conditions with duration hints', () => {
    expect(buildConditionSummaries(['poisoned'], { poisoned: 2 })).toEqual([
      {
        key: 'poisoned',
        label: '中毒',
        tone: 'harm',
        summary: '攻击骰和属性检定处于劣势。',
        title: '中毒：攻击骰和属性检定处于劣势。 持续：2 轮。',
        duration: 2,
      },
    ])
  })

  it('describes a Frost world handoff without promising a new caster turn', () => {
    const durations = {
      ray_of_frost: { clock: 'caster_turn', expires_on: 'world_time', remaining_seconds: 6 },
    }
    const summary = buildConditionSummaries(['ray_of_frost'], durations)[0]
    expect(summary.summary).toContain('6 秒')
    expect(summary.summary).toContain('游戏时间')
    expect(summary.summary).not.toContain('施法者下一回合')
    expect(summary.title).not.toContain('1 轮')
    const [tag] = buildConditionImpactTags(['ray_of_frost'], durations)
    expect(tag.title).toContain('6 秒游戏时间')
    expect(tag.title).not.toContain('施法者下一回合')
  })

  it('marks resistance-style conditions as buffs', () => {
    expect(buildConditionSummaries(['fire_resistance'])[0]).toMatchObject({
      key: 'fire_resistance',
      label: '火焰抗性',
      tone: 'buff',
    })
    expect(formatConditionLabel('fire_resistance')).toBe('火焰抗性')
    expect(formatConditionLabel('marked')).toBe('标记')
    expect(formatConditionLabel('custom_state')).toBe('Custom State')
  })

  it('builds compact deduped impact tags for tactical reading', () => {
    const tags = buildConditionImpactTags(['restrained', 'paralyzed', 'fire_resistance'], { restrained: 2 })
    const labels = tags.map(tag => tag.label)

    expect(labels).toEqual(expect.arrayContaining([
      '速度 0',
      '受击优势',
      '攻击劣势',
      '重击风险',
    ]))
    expect(tags.find(tag => tag.label === '速度 0')?.title).toContain('束缚 (2轮) / 麻痹')
  })

  it('surfaces resistance and generic beneficial effects as good impacts', () => {
    expect(buildConditionImpactTags(['fire_resistance'])).toEqual([
      expect.objectContaining({ key: 'resist', label: '抗性', tone: 'good' }),
    ])
    expect(buildConditionImpactTags(['blessed'])).toEqual([
      expect.objectContaining({ key: 'roll_bonus', label: '攻击/豁免 +d4', tone: 'good' }),
    ])
  })
})
