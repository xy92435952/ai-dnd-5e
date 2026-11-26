import { describe, expect, it } from 'vitest'
import { buildCombatLogView } from '../combatLog'
import { buildHazardDiceResult, formatHazardLog } from '../combatHazards'

describe('combatHazards', () => {
  const savedHazard = {
    triggered: true,
    target_id: 'char-1',
    target_name: 'Hero',
    label: 'sparking conduit',
    terrain: 'hazard',
    cell: '6_5',
    damage_dice: '2d6',
    damage_type: 'lightning',
    damage_roll: { notation: '2d6', rolls: [4, 4], total: 8 },
    rolled_damage: 8,
    damage: 4,
    final_damage: 4,
    hp_before: 10,
    hp_after: 6,
    saving_throw: {
      ability: 'dex',
      d20: 15,
      modifier: 2,
      total: 17,
      dc: 13,
      success: true,
    },
    save_success: true,
  }
  const turnStartHazard = {
    ...savedHazard,
    trigger: 'turn_start',
    target_name: 'Goblin',
    label: 'Sparking Conduit',
    damage: 8,
    final_damage: 8,
    hp_before: 12,
    hp_after: 4,
    saving_throw: {
      ability: 'dex',
      d20: 4,
      modifier: 1,
      total: 5,
      dc: 99,
      success: false,
    },
    save_success: false,
  }
  const immuneTurnStartHazard = {
    ...turnStartHazard,
    damage: 0,
    final_damage: 0,
    damage_after_save: 8,
    hp_after: 12,
    resistance_applied: true,
  }
  const resistantTurnStartHazard = {
    ...turnStartHazard,
    damage: 4,
    final_damage: 4,
    damage_after_save: 8,
    hp_after: 8,
    resistance_applied: true,
  }
  const vulnerableTurnStartHazard = {
    ...turnStartHazard,
    damage: 16,
    final_damage: 16,
    damage_after_save: 8,
    hp_after: 0,
    resistance_applied: true,
  }

  it('labels a saved Feather Fall expiry with its original trap save and damage dice', () => {
    const hazard = { trigger: 'feather_fall_expiration', target_name: '队友', label: '坍塌木板',
      damage: 7, damage_type: 'fall', damage_roll: { notation: '2d6', total: 7 },
      saving_throw: { ability: 'dex', d20: 3, modifier: 2, total: 5, dc: 12, success: false } }
    for (const dice of [buildHazardDiceResult(hazard), { hazard }]) {
      const view = buildCombatLogView({ role: 'system', log_type: 'combat', dice_result: dice })
      expect(view.sections.find(row => row.kind === 'rules').items).toContain(
        '环境DC · 坍塌木板 · 敏捷豁免 · DC12 · 羽落术到期',
      )
      expect(view.sections.find(row => row.kind === 'dice').items).toContain('伤害骰 2d6 = 7 坠落')
    }
  })

  it('formats movement hazard logs with localized save and damage details', () => {
    expect(formatHazardLog(savedHazard)).toBe(
      'Hero 触发 sparking conduit，敏捷豁免 17 vs DC13 成功，受到 4 闪电伤害（HP 10→6）',
    )
  })

  it.each([false, true])('shows the injury and its separate concentration result (broken=%s)', broke => {
    const check = { type: 'concentration', spell_name: 'Bless', dc: 10, total: broke ? 8 : 20, broke }
    const hazard = { ...savedHazard, concentration_check: check }
    const text = formatHazardLog(hazard)
    expect(text).toContain('敏捷豁免 17 vs DC13 成功')
    expect(text).toContain('受到 4 闪电伤害（HP 10→6）')
    expect(text).toContain(`专注豁免 ${check.total} vs DC10，${broke ? '专注中断' : '维持专注'}【Bless】`)
    expect(buildHazardDiceResult(hazard).concentration_check).toEqual(check)
    expect(buildHazardDiceResult(hazard).total_damage).toBe(4)
  })

  it('explains automatic concentration loss without inventing a roll', () => {
    const hazard = { ...savedHazard, hp_after: 0,
      concentration_check: { automatic: true, broke: true, spell_name: 'Web', reason: 'incapacitated' } }
    expect(formatHazardLog(hazard)).toContain('失去行动能力，专注中断【Web】')
    expect(formatHazardLog(hazard)).not.toContain('专注豁免')
    expect(buildHazardDiceResult(hazard).concentration_check.automatic).toBe(true)
  })

  it('builds combat-log dice payloads that expose hazard saves, damage dice, and final damage', () => {
    const dice = buildHazardDiceResult(savedHazard)

    expect(dice).toMatchObject({
      type: 'hazard',
      label: 'sparking conduit',
      cell: '6_5',
      damage: 8,
      total_damage: 4,
      damage_type: 'lightning',
      dc_source: expect.objectContaining({
        type: 'environment',
        label: 'sparking conduit',
        ability: 'dex',
        dc: 13,
        trigger: 'movement_hazard',
      }),
      saving_throw: expect.objectContaining({ ability: 'dex', total: 17, dc: 13, success: true }),
      target_state: expect.objectContaining({
        target_id: 'char-1',
        target_name: 'Hero',
        hp_after: 6,
      }),
    })

    const view = buildCombatLogView({
      role: 'system',
      log_type: 'combat',
      content: formatHazardLog(savedHazard),
      dice_result: dice,
    })

    expect(view.feedback).toEqual([{ kind: 'save-success', label: '豁免成功' }])
    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: ['环境DC · sparking conduit · 敏捷豁免 · DC13 · 进入触发'],
    })
    expect(view.sections.find(section => section.kind === 'dice')).toEqual({
      kind: 'dice',
      label: '骰子',
      items: [
        'Hero 敏捷豁免 d20 15 +2 = 17 vs DC13 → 成功',
        '伤害骰 2d6 = 8 闪电',
        '伤害 8',
        '实际伤害 4',
      ],
    })
  })

  it('labels start-of-turn hazard DC sources without falling back to enter-trigger copy', () => {
    const dice = buildHazardDiceResult(turnStartHazard)

    expect(dice).toMatchObject({
      type: 'hazard',
      trigger: 'turn_start_hazard',
      dc_source: expect.objectContaining({
        type: 'environment',
        label: 'Sparking Conduit',
        ability: 'dex',
        dc: 99,
        trigger: 'turn_start_hazard',
      }),
    })

    const liveView = buildCombatLogView({
      role: 'system',
      log_type: 'combat',
      content: formatHazardLog(turnStartHazard),
      dice_result: dice,
    })
    expect(liveView.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: ['环境DC · Sparking Conduit · 敏捷豁免 · DC99 · 回合开始触发'],
    })

    const refreshedView = buildCombatLogView({
      role: 'system',
      log_type: 'combat',
      content: 'Goblin starts turn in Sparking Conduit.',
      dice_result: { hazard: turnStartHazard },
    })
    expect(refreshedView.sections.find(section => section.kind === 'rules')?.items).toContain(
      '环境DC · Sparking Conduit · 敏捷豁免 · DC99 · 回合开始触发',
    )
  })

  it('shows return contacts consistently in live and persisted hazard logs', () => {
    const hazard = { ...turnStartHazard, trigger: 'banishment_return' }
    expect(formatHazardLog(hazard)).toContain('返场触发')
    for (const dice of [buildHazardDiceResult(hazard), { hazard }]) {
      const view = buildCombatLogView({ role: 'system', log_type: 'combat', dice_result: dice })
      expect(view.sections.find(section => section.kind === 'rules')?.items).toContain(
        '环境DC · Sparking Conduit · 敏捷豁免 · DC99 · 放逐返场触发',
      )
    }
  })

  it('does not describe a cancelled return contact as movement or damage', () => {
    const text = formatHazardLog({ target_name: 'Hero', trigger: 'banishment_return', cancelled: true })
    expect(text).toContain('取消尚未结算的返场危险')
    expect(text).not.toContain('移动')
    expect(text).not.toContain('受到')
  })

  it('keeps paid return damage when its old concentration choice is cancelled', () => {
    const text = formatHazardLog({ trigger: 'banishment_return', final_damage: 5,
      concentration_check: { cancelled: true } })
    expect(text).toContain('受到 5伤害')
    expect(text).toContain('关闭旧专注豁免')
    expect(text).not.toContain('维持专注')
  })

  it('explains hazard damage immunity when final damage is reduced to zero', () => {
    const view = buildCombatLogView({
      role: 'system',
      log_type: 'combat',
      content: formatHazardLog(immuneTurnStartHazard),
      dice_result: { hazard: immuneTurnStartHazard },
    })

    expect(view.sections.find(section => section.kind === 'rules')?.items).toEqual([
      '闪电免疫伤害 · 闪电 · 8 -> 0',
      '环境DC · Sparking Conduit · 敏捷豁免 · DC99 · 回合开始触发',
    ])
    expect(view.sections.find(section => section.kind === 'dice')?.items).toEqual([
      'Goblin 敏捷豁免 d20 4 +1 = 5 vs DC99 → 失败',
      '伤害骰 2d6 = 8 闪电',
      '伤害 8',
      '实际伤害 0',
    ])
  })

  it('explains hazard damage resistance when final damage is reduced', () => {
    const view = buildCombatLogView({
      role: 'system',
      log_type: 'combat',
      content: formatHazardLog(resistantTurnStartHazard),
      dice_result: { hazard: resistantTurnStartHazard },
    })

    expect(view.sections.find(section => section.kind === 'rules')?.items).toEqual([
      '闪电抗性减伤 · 闪电 · 8 -> 4',
      '环境DC · Sparking Conduit · 敏捷豁免 · DC99 · 回合开始触发',
    ])
  })

  it('explains hazard damage vulnerability when final damage is increased', () => {
    const view = buildCombatLogView({
      role: 'system',
      log_type: 'combat',
      content: formatHazardLog(vulnerableTurnStartHazard),
      dice_result: { hazard: vulnerableTurnStartHazard },
    })

    expect(view.sections.find(section => section.kind === 'rules')?.items).toEqual([
      '闪电易伤增伤 · 闪电 · 8 -> 16',
      '环境DC · Sparking Conduit · 敏捷豁免 · DC99 · 回合开始触发',
    ])
  })
})
