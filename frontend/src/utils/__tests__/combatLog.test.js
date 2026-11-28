import { describe, expect, it } from 'vitest'
import {
  buildCombatLogImpactSummary,
  buildCombatLogView,
  buildCombatResultImpactSummary,
  buildCombatStateChangeSummary,
} from '../combatLog'

describe('combatLog', () => {
  it('shows the recorded Confusion attack after a Shield stops it', () => {
    const saved = { role: 'system', log_type: 'combat', dice_result: {
      confusion_attack: {
        type: 'confusion_random_melee_attack', hit: false, damage: 0, damage_roll: null,
        attack: { d20: 12, attack_bonus: 5, attack_total: 17, target_ac: 20, hit: false },
      },
    } }
    const original = JSON.stringify(saved)
    const view = buildCombatLogView(JSON.parse(original))
    expect(view.feedback).toContainEqual({ kind: 'miss', label: '未命中' })
    expect(view.sections.find(section => section.kind === 'rules').items).toContain('未命中 · 17 vs AC20')
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['d20 12 +5 = 17'])
    expect(JSON.stringify(saved)).toBe(original)
  })

  it('shows actual weapon damage and the critical roll from a settled Confusion attack', () => {
    const view = buildCombatLogView({ dice_result: { confusion_attack: {
      type: 'confusion_random_melee_attack', hit: true, damage: 7,
      attack: { d20: 20, attack_bonus: 5, attack_total: 25, target_ac: 26, hit: true, is_crit: true },
    } } })
    expect(view.sections.find(section => section.kind === 'rules').items).toContain('暴击命中 · 25 vs AC26')
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['d20 20 +5 = 25', '伤害 7'])
  })

  it('shows the original Confusion melee rider and resisted damage by type', () => {
    const log = { dice_result: { confusion_attack: {
      type: 'confusion_random_melee_attack', hit: true, damage: 9,
      attack: { d20: 12, attack_bonus: 5, attack_total: 17, target_ac: 15, hit: true },
      damage_roll: { total: 5, hit_rider_rolls: [
        { source: 'absorb_elements', damage_type: 'cold', notation: '3d6', rolls: [3, 3, 3], total: 9 },
      ] },
      damage_resolution_components: [
        { damage_type: 'fire', damage_before_resistance: 5, damage_after_resistance: 5 },
        { damage_type: 'cold', damage_before_resistance: 9, damage_after_resistance: 4 },
      ],
    } } }
    const view = buildCombatLogView(JSON.parse(JSON.stringify(log)))
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual([
      'd20 12 +5 = 17', '伤害 9', '吸收元素附伤（寒冷） 3d6 (3+3+3) = 9', '火焰：5 → 5', '寒冷：9 → 4',
    ])
  })

  it.each([
    ['push', { protected: true }, '推离 5 尺', '羽落术缓降'],
    ['pull', { applied: true, final_damage: 7 }, '拉近 5 尺', '坠落伤害 7'],
  ])('shows the original recharge save and the distinct %s and fall results in current and saved logs', (type, fall, moveText, fallText) => {
    const save = { ability: 'str', total: 2, dc: 12, success: false }
    const targets = [{ target_id: 'ward', target_name: '守卫', damage: 0, save,
      forced_movement: { type, applied: true, distance_ft: 5, steps: 1, fall } }]
    const current = { special: { displacement_only: true }, save, target_results: targets, damage: 0 }
    const saved = { special: { ability: 'Ledge Gust', displacement_only: true, save, targets, damage: null } }
    for (const dice_result of [current, JSON.parse(JSON.stringify(saved))]) {
      const view = buildCombatLogView({ dice_result })
      expect(view.feedback).toContainEqual({ kind: 'save-failure', label: '豁免失败' })
      const rows = view.sections.find(section => section.kind === 'dice').items
      expect(rows).toEqual([
        '守卫：力量豁免 2 / DC 12，失败',
        `守卫：${moveText}`,
        `守卫：${fallText}`,
      ])
    }
  })

  it('shows each saved Acid target and the mixed outcome before and after snapshot reload', () => {
    const targets = [
      { target_id: 'covered', target_name: '掩护目标', damage: 0,
        save: { ability: 'dex', d20: 13, modifier: 0, cover_bonus: 2, total: 15, dc: 15, success: true } },
      { target_id: 'adjacent', target_name: '相邻目标', damage: 6,
        save: { ability: 'dex', d20: 1, modifier: 0, cover_bonus: 2, total: 3, dc: 15, success: false } },
    ]
    const saved = { id: 'saved-acid-result', role: 'player', log_type: 'combat',
      content: '规则结算已完成。', dice_result: { damage: 6, save_result: targets[0].save,
        target_results: targets, dice: { target_results: targets } } }
    const original = JSON.stringify(saved)
    const live = buildCombatLogView(saved)
    const reloaded = buildCombatLogView(JSON.parse(original))
    expect(live.feedback).toEqual([{ kind: 'multi-save', label: '2目标：1成功、1失败' }])
    expect(live.sections.find(section => section.kind === 'dice').items).toEqual([
      '掩护目标：敏捷豁免 15 / DC 15，成功；掩护 +2；伤害 0',
      '相邻目标：敏捷豁免 3 / DC 15，失败；掩护 +2；伤害 6',
      '伤害 6',
    ])
    expect(reloaded).toEqual(live)
    expect(JSON.stringify(saved)).toBe(original)
  })

  it('reads nested saved target results without inventing missing cover or zero damage', () => {
    const view = buildCombatLogView({ dice_result: { save_result: { success: false }, dice: { target_results: [
      { target_id: 'first', target_name: '旧目标', save: { ability: 'dex', total: 10, dc: 15, success: false } },
      { target_id: 'second', target_name: '重掩护目标', damage: 0,
        save: { ability: 'dex', cover_bonus: 5, total: 15, dc: 15, success: true } },
    ] } } })
    expect(view.feedback).toEqual([{ kind: 'multi-save', label: '2目标：1成功、1失败' }])
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual([
      '旧目标：敏捷豁免 10 / DC 15，失败',
      '重掩护目标：敏捷豁免 15 / DC 15，成功；掩护 +5；伤害 0',
    ])
  })

  it.each(['advantage', 'disadvantage'])('shows both saved d20 values for %s', selection => {
    const d20 = selection === 'advantage' ? 18 : 13
    const view = buildCombatLogView({ dice_result: { attack: {
      d20, attack_bonus: 5, attack_total: d20 + 5, d20_rolls: [18, 13], d20_selection: selection,
    } } })
    expect(view.sections.find(section => section.kind === 'dice').items)
      .toContain(`d20 [18 / 13] ${selection === 'advantage' ? '取高' : '取低'} ${d20} +5 = ${d20 + 5}`)
  })
  it('does not reconstruct a pair when advantage and disadvantage cancel', () => {
    const view = buildCombatLogView({ dice_result: { attack: { d20: 18, attack_total: 23,
      roll_state: 'cancelled', disadvantage_sources: ['nonproficient armor'], advantage_sources: ['target prone'] } } })
    expect(view.sections.find(section => section.kind === 'dice').items).toContain('d20 18 +5 = 23')
  })
  it('shows persisted dispel checks without treating unknown levels as zero', () => {
    const view = buildCombatLogView({ dice_result: { dice: { dispel_results: [
      { spell_name: 'Bless', spell_level: 1, status: 'ended', check: null },
      { spell_name: 'Web', spell_level: 5, status: 'failed', check: { rolls: [20, 7], d20: 7, modifier: 4, total: 11, dc: 15 } },
      { spell_name: 'Sleep', spell_level: null, status: 'unknown_level' },
    ] } } })
    const rows = view.sections.find(section => section.kind === 'dice').items
    expect(rows).toContain('Bless（1环）：自动解除')
    expect(rows).toContain('Web（5环）：d20 [20 / 7] 取低值 +4 = 11 / DC 15，未解除')
    expect(rows).toContain('Sleep：来源环级未知，保留效果')
  })
  it('explains actual weapon distance and long range disadvantage', () => {
    const view = buildCombatLogView({ dice_result: { attack: { d20: 12, attack_total: 19, hit: true,
      weapon_range: { distance: 25, normal: 20, long: 60, disadvantage: true } } } })
    expect(view.sections.find(section => section.kind === 'dice').items)
      .toContain('武器射程：距离 25 尺，正常 20 / 最远 60 尺（远距劣势）')
  })

  it.each(['dice', 'damage_roll'])('shows the original absorbed spell damage dice from %s', key => {
    const view = buildCombatLogView({ dice_result: { damage: 12,
      [key]: { hit_rider_rolls: [
        { source: 'absorb_elements', damage_type: 'cold', notation: '2d6', rolls: [2, 3], total: 5 },
        { source: 'absorb_elements', damage_type: 'cold', notation: '2d6', rolls: [1, 3], total: 4 },
      ] },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual([
      '伤害 12', '吸收元素附伤（寒冷） 2d6 (2+3) = 5', '吸收元素附伤（寒冷） 2d6 (1+3) = 4',
    ])
  })
  it('separates reaction reduction from the following resistance in the damage log', () => {
    const view = buildCombatLogView({ dice_result: { total_damage: 2,
      damage_resolution_components: [{ damage_type: 'slashing', damage_before_reaction: 11,
        reaction_reduction: 6, damage_before_resistance: 5, damage_after_resistance: 2 }] } })
    const dice = view.sections.find(section => section.kind === 'dice').items
    expect(dice).toContain('挥砍：11 − 反应减免6 → 5 → 2')
  })
  it('shows each complete damage type even when resistance and vulnerability cancel in the total', () => {
    const view = buildCombatLogView({ dice_result: { damage: 3, total_damage: 6,
      damage_resolution_components: [
        { damage_type: 'slashing', damage_before_resistance: 3, damage_after_resistance: 0, resistance_applied: true },
        { damage_type: 'necrotic', damage_before_resistance: 3, damage_after_resistance: 6, resistance_applied: true },
      ] } })
    const dice = view.sections.find(section => section.kind === 'dice').items
    expect(dice).toContain('挥砍：3 → 0')
    expect(dice).toContain('黯蚀：3 → 6')
  })
  it('does not invent a zero adjustment from an absent or malformed damage component', () => {
    const view = buildCombatLogView({ dice_result: { total_damage: 4,
      damage_resolution_components: [null, {}, { damage_type: 'fire', damage_before_resistance: null, damage_after_resistance: 4 }] } })
    expect(JSON.stringify(view)).not.toContain('→')
  })
  it.each([true, false])('explains Protection as an attack modifier rather than fixed damage prevention (%s)', used => {
    const view = buildCombatLogView({ dice_result: { type: 'reaction', reaction_type: used ? 'protection' : 'decline',
      protection: { used, protected_name: '同伴' } } })
    expect(JSON.stringify(view)).toContain(used ? '护卫 同伴：已消耗反应，本次攻击加入劣势' : '放弃护卫，保留反应')
  })
  it('localizes Protection when another advantage cancels it', () => {
    const view = buildCombatLogView({ dice_result: { attack: { advantage: false, disadvantage: false,
      advantage_sources: ['target restrained'], disadvantage_sources: ['protection fighting style'] } } })
    expect(JSON.stringify(view)).toContain('护卫：持盾者消耗反应干扰本次攻击')
    expect(JSON.stringify(view)).toContain('优势抵消')
  })
  it.each(['pending', 'hit', 'miss'])('shows Commanders Strike damage only after defense settlement (%s)', phase => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      type: 'reaction', reaction_type: 'commanders_melee', attack: { hit: phase !== 'miss' },
      awaiting_damage: phase === 'pending', damage: phase === 'pending' ? null : phase === 'hit' ? 10 : 0,
      damage_type: 'slashing', maneuver_damage: phase === 'hit' ? { name: 'commanders', count: 1, faces: 10, rolls: [3], total: 3 } : null,
    } })
    expect(JSON.stringify(view)).toContain(phase === 'pending' ? '等待目标完成防御裁定' : phase === 'hit' ? '指挥官突击：10点挥砍伤害' : '指挥官突击未命中')
    if (phase === 'hit') expect(view.sections.find(section => section.kind === 'dice').items).toContain('指挥官突击 1d10 (3) = 3')
  })
  it.each([true, false])('explains the counterattack result and its paid resource (hit=%s)', hit => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      type: 'reaction', reaction_type: 'riposte', attack: { hit }, damage: hit ? 12 : 0, damage_type: 'slashing',
      riposte: hit ? { count: 2, faces: 10, rolls: [3, 4], total: 7 } : null,
    } })
    expect(JSON.stringify(view)).toContain(hit ? '反击命中：12点挥砍伤害' : '反击未命中，已消耗反应和优势骰')
    if (hit) expect(view.sections.find(section => section.kind === 'dice').items).toContain('反击 2d10 (3+4) = 7')
  })
  it('shows the actual parry die and Dexterity modifier without treating it as healing', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      type: 'reaction', reaction_type: 'parry', parry: { faces: 10, rolls: [3], total: 3, dex_modifier: 2, reduction: 5 },
      damage_before_reaction: 3, damage_after_reaction: 0, actual_damage_prevented: 3,
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toContain('招架 1d10 (3) +2 = 减伤5')
    expect(JSON.stringify(view)).toContain('实际减少3')
  })
  it('shows that evasive AC has already ended at the end of the move', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      evasive_footwork: { faces: 10, rolls: [4], total: 4, ac_bonus: 4, ended: true },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toContain('闪避步法 1d10 (4) = 4；移动期间AC+4，停步后已结束')
  })
  it.each(['dice', 'damage_roll'])('shows a feint carried inside %s', key => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      [key]: { maneuver_damage: { name: 'feinting', count: 1, faces: 8, rolls: [6], total: 6 } },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toContain('佯攻 1d8 (6) = 6')
  })
  it.each([['feinting', '佯攻'], ['maneuvering', '机动']])('shows %s bonus damage with its own label', (name, label) => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name, count: 2, faces: 10, rolls: [3, 4], total: 7 },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toContain(`${label} 2d10 (3+4) = 7`)
  })
  it('shows distracting damage and the opening without inventing a saving throw', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name: 'distracting', count: 2, faces: 10, rolls: [3, 4], total: 7 },
      maneuver_effect: { name: 'distracting', condition: 'distracted' },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual([
      '扰乱 2d10 (3+4) = 7', '扰乱：其他角色的下一次攻击具有优势，至施加者下一回合开始',
    ])
  })
  it.each([false, true])('distinguishes dropped objects from Weapon Bond protection (%s)', protectedByBond => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name: 'disarm', count: 1, faces: 10, rolls: [4], total: 4 },
      maneuver_effect: { name: 'disarm', save: { total: 5, dc: 15, success: false },
        item_name: '匕首', dropped: !protectedByBond, weapon_bond_protected: protectedByBond },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual([
      '缴械 1d10 (4) = 4', '缴械力量豁免 5 vs DC15：失败', protectedByBond ? '武器绑定阻止掉落' : '匕首落在目标脚下',
    ])
  })
  it('separates push distance, save and terrain damage from weapon damage', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name: 'pushing', count: 1, faces: 10, rolls: [4], total: 4 },
      maneuver_effect: { name: 'pushing', save: { total: 5, dc: 15, success: false },
        distance_ft: 10, blocked_by: 'wall', hazards: [{ label: '火堆', final_damage: 3 }] },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual([
      '推离 1d10 (4) = 4', '推离力量豁免 5 vs DC15：失败', '实际推离 10尺（路线受阻）', '火堆：3点伤害',
    ])
  })
  it('reports menacing immunity without saying that the creature resisted prone', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name: 'menacing', count: 1, faces: 10, rolls: [4], total: 4 },
      maneuver_effect: { name: 'menacing', save: { skipped: true, success: true, reason: 'condition_immunity' } },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['威吓 1d10 (4) = 4', '威吓：免疫恐惧'])
  })
  it('separates goading weapon damage from its Wisdom save', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name: 'goading', count: 1, faces: 10, rolls: [4], total: 4 },
      maneuver_effect: { name: 'goading', save: { total: 8, dc: 15, success: false } },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['挑衅 1d10 (4) = 4', '挑衅感知豁免 8 vs DC15：失败'])
  })
  it('keeps trip damage and its saving throw distinct', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      maneuver_damage: { name: 'trip', count: 2, faces: 10, rolls: [3, 4], total: 7 },
      maneuver_effect: { name: 'trip', save: { total: 8, dc: 15, success: false } },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['绊摔 2d10 (3+4) = 7', '绊摔力量豁免 8 vs DC15：失败'])
  })
  it.each([
    { outcome: 'waiting', awaiting: true, damage: null, text: '次目标等待结算' },
    { outcome: 'settled', awaiting: false, damage: 1, text: '实际伤害 1' },
    { outcome: 'no damage', awaiting: false, damage: 0, text: '实际伤害 0' },
  ])('keeps the original sweeping die and labels the secondary target while $outcome', ({ awaiting, damage, text }) => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      damage: 9, total_damage: 9,
      sweeping_attack: { target_name: 'Second', damage_roll: { total: 3 }, total_damage: damage, awaiting_damage: awaiting },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['伤害 9', `横扫 Second：优势骰 3，${text}`])
  })
  it('identifies a sweep blocked by its target AC separately from hit damage', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      damage: 9, total_damage: 9,
      sweeping_attack: { target_name: 'Second', damage_roll: { total: 5 },
        attack_total: 18, target_ac: 20, hit: false, total_damage: 0 },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(
      ['伤害 9', '横扫 Second：优势骰 5，未命中（攻击总值 18 / AC 20）'])
  })
  it('renders an absorption reaction whose sweep marker has no attack dice summary', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', content: '吸收元素生效。', dice_result: {
      type: 'reaction', reaction_type: 'decline', sweeping_attack: true,
      damage_roll: { total: 5, rolls: [5] }, original_damage: 5, reduced_damage: 2,
    } })
    expect(view.sections.flatMap(section => section.items || [])).not.toContain('横扫 undefined：优势骰 undefined，实际伤害 undefined')
  })
  it('explains Precision and critical Lunging dice in persistent combat logs', () => {
    const view = buildCombatLogView({ role: 'player', log_type: 'combat', dice_result: {
      attack: { d20: 5, attack_bonus: 5, attack_total: 16, hit: true, maneuver: { name: 'precision', roll: 6 } },
      maneuver_damage: { name: 'lunging', count: 2, faces: 8, rolls: [3, 4], total: 7 },
    } })
    expect(view.sections.find(section => section.kind === 'dice').items).toEqual(['d20 5 +5 +精准 6 = 16', '突刺 2d8 (3+4) = 7'])
  })
  it('separates attack rules, dice, narration, and hp state changes', () => {
    const view = buildCombatLogView({
      role: 'player',
      content: 'Tester 劈中训练假人。',
      log_type: 'combat',
      dice_result: {
        attack: {
          d20: 14,
          attack_bonus: 5,
          attack_total: 19,
          target_ac: 13,
          hit: true,
        },
        damage: 6,
        total_damage: 4,
      },
      state_changes: ['训练假人 HP 7 -> 3', '动作已用'],
    })

    expect(view.roleLabel).toBe('玩家')
    expect(view.tone).toBe('dmg')
    expect(view.feedback).toEqual([{ kind: 'hit', label: '命中' }])
    expect(view.sections).toEqual([
      { kind: 'rules', label: '规则', items: ['命中 · 19 vs AC13'] },
      { kind: 'dice', label: '骰子', items: ['d20 14 +5 = 19', '伤害 6', '实际伤害 4'] },
      { kind: 'narration', label: '叙事', items: ['Tester 劈中训练假人。'] },
      { kind: 'state', label: '状态', items: ['训练假人 HP 7 -> 3', '动作已用'] },
    ])
  })

  it('surfaces attack advantage and disadvantage sources as rule rows', () => {
    const view = buildCombatLogView({
      role: 'enemy',
      log_type: 'combat',
      content: 'Dodge Pressure Duelist swings at the guarded hero.',
      dice_result: {
        attack: {
          d20: 6,
          attack_bonus: 5,
          attack_total: 11,
          target_ac: 16,
          hit: false,
          roll_state: 'disadvantage',
          disadvantage: true,
          disadvantage_sources: ['target dodging'],
        },
      },
    })

    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: [
        '未命中 · 11 vs AC16',
        '劣势',
        '劣势: 目标闪避',
      ],
    })
  })

  it('summarizes result payload state changes without depending on narration text', () => {
    expect(buildCombatStateChangeSummary({
      target_id: 'enemy-1',
      target_new_hp: 0,
      target_state: {
        target_id: 'enemy-1',
        hp_current: 0,
        death_saves: { successes: 0, failures: 1 },
        conditions: ['unconscious'],
        life_state: 'dying',
      },
      remaining_slots: { '1st': 1 },
      turn_state: {
        action_used: true,
        reaction_used: true,
        attacks_made: 1,
        attacks_max: 2,
        movement_used: 2,
        movement_max: 6,
      },
      combat_over: true,
    }, {
      targetName: '训练假人',
      hpBefore: 7,
    })).toEqual([
      '训练假人 HP 7 -> 0',
      '死亡豁免 成功 0/3，失败 1/3',
      '训练假人 状态 unconscious',
      '法术位剩余 1环 1',
      '动作已用，反应已用，攻击 1/2，移动剩余 4/6',
      '战斗结束',
    ])
  })

  it('keeps miss and death-save dice visually distinct', () => {
    expect(buildCombatLogView({
      role: 'system',
      log_type: 'dice',
      content: 'Tester 死亡豁免成功并稳定下来。',
      dice_result: { type: 'death_save', d20: 17 },
    })).toMatchObject({
      tone: 'dice',
      sections: expect.arrayContaining([
        { kind: 'dice', label: '骰子', items: ['死亡豁免 d20 17'] },
      ]),
    })

    expect(buildCombatLogView({
      role: 'enemy',
      log_type: 'combat',
      content: '哥布林挥空。',
      dice_result: {
        attack: { d20: 3, attack_total: 7, target_ac: 15, hit: false },
      },
    })).toMatchObject({
      tone: 'miss',
    })
  })

  it('builds outcome feedback for attacks, saves, death saves, and concentration breaks', () => {
    expect(buildCombatLogView({
      dice_result: { attack: { hit: false, attack_total: 7, target_ac: 15 } },
    }).feedback).toEqual([{ kind: 'miss', label: '未命中' }])

    expect(buildCombatLogView({
      dice_result: { attack: { hit: true, is_crit: true, attack_total: 25, target_ac: 15 } },
    }).feedback).toEqual([{ kind: 'crit', label: '暴击' }])

    expect(buildCombatLogView({
      dice_result: { save_success: true },
    }).feedback).toEqual([{ kind: 'save-success', label: '豁免成功' }])

    expect(buildCombatLogView({
      dice_result: { save_result: { success: false } },
    }).feedback).toEqual([{ kind: 'save-failure', label: '豁免失败' }])

    expect(buildCombatLogView({
      dice_result: { type: 'death_save', d20: 12, outcome: 'stable' },
    }).feedback).toEqual([{ kind: 'death-save-success', label: '死亡豁免成功' }])

    expect(buildCombatLogView({
      dice_result: { type: 'death_save', d20: 5, outcome: 'failure' },
    }).feedback).toEqual([{ kind: 'death-save-failure', label: '死亡豁免失败' }])

    expect(buildCombatLogView({
      state_changes: ['专注中断：祝福术'],
    }).feedback).toEqual([{ kind: 'concentration-break', label: '专注中断' }])
  })

  it('surfaces defender interception as a rule and feedback badge', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Shield Guard knocks the blade aside.',
      dice_result: {
        attack: {
          d20: 12,
          attack_bonus: 5,
          attack_total: 17,
          target_ac: 18,
          hit: false,
          defender_interception: {
            defender_name: 'Shield Guard',
            protected_target_name: 'Cult Priest',
            effect: 'disadvantage',
          },
        },
      },
    })

    expect(view.feedback).toEqual([
      { kind: 'miss', label: '未命中' },
      { kind: 'defender-interception', label: '护卫干扰' },
    ])
    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: [
        '未命中 · 17 vs AC18',
        'Shield Guard 护卫干扰：保护 Cult Priest，本次攻击劣势',
      ],
    })
  })

  it('does not infer a miss from spell damage logs without attack outcome', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Fire Bolt scorches Voltaic Spark.',
      dice_result: {
        attack: {},
        damage: 6,
        total_damage: 6,
      },
      state_changes: ['Voltaic Spark HP 15 -> 9'],
    })

    expect(view.tone).toBe('dmg')
    expect(view.feedback).toEqual([])
    expect(view.sections.find(section => section.kind === 'rules')).toBeUndefined()
  })

  it('summarizes reaction hp rollback from reaction effects', () => {
    expect(buildCombatStateChangeSummary({
      reaction_type: 'shield',
      reaction_effect: {
        hp_before_reaction: 3,
        hp_after_reaction: 12,
        hp_restored: 9,
      },
      turn_state: { reaction_used: true },
    }, {
      targetName: 'Tester',
    })).toEqual([
      'Tester HP 3 -> 12（反应恢复 9）',
      '反应已用',
    ])
  })

  it('does not duplicate reaction hp rollback when target_state is also present', () => {
    const summary = buildCombatStateChangeSummary({
      reaction_type: 'shield',
      reaction_effect: {
        hp_before_reaction: 3,
        hp_after_reaction: 12,
        hp_restored: 9,
      },
      target_state: {
        target_id: 'char-2',
        hp_current: 12,
      },
      turn_state: { reaction_used: true },
    }, {
      targetName: 'Tester',
    })

    expect(summary.some(item => item.startsWith('Tester HP 3 -> 12'))).toBe(true)
    expect(summary).not.toContain('Tester HP 12')
  })

  it('summarizes defender interception from action result payloads', () => {
    expect(buildCombatStateChangeSummary({
      defender_interception: {
        defender_name: 'Shield Guard',
        protected_target_name: 'Cult Priest',
      },
      turn_state: { reaction_used: true },
    })).toEqual([
      '反应已用',
      'Shield Guard 护卫干扰：保护 Cult Priest，本次攻击劣势',
    ])
  })

  it('summarizes skirmisher reposition from ai turn payloads', () => {
    expect(buildCombatStateChangeSummary({
      skirmisher_reposition: {
        from: { x: 5, y: 2 },
        to: { x: 5, y: 0 },
        steps: 2,
      },
    })).toEqual([
      '游击撤步 10ft：5,2 -> 5,0',
    ])
  })

  it('explains reaction damage prevention and Cutting Words rules in state summaries', () => {
    expect(buildCombatStateChangeSummary({
      reaction_type: 'cutting_words_damage',
      reaction_effect: {
        cutting_words: { type: 'cutting_words', die: 'd8', roll: 3 },
        damage_roll_before: 8,
        damage_roll_after: 5,
        damage_prevented: 3,
        hp_restored: 3,
      },
      turn_state: { reaction_used: true },
    })).toEqual([
      'Cutting Words d8=3: damage 8 -> 5; prevented 3',
      '反应已用',
    ])
  })

  it('renders Cutting Words and contested grapple rules in combat log views', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Lore Bard grapples the guard.',
      dice_result: {
        type: 'grapple',
        success: true,
        attacker_roll: { total: 18 },
        target_roll: { total: 17 },
        cutting_words: {
          type: 'cutting_words',
          die: 'd8',
          roll: 3,
          check_total_before: 20,
          check_total_after: 17,
          check_prevented: 3,
        },
      },
    })

    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: [
        'Grapple contest: attacker 18 vs target 17; success',
        'Cutting Words d8=3: check 20 -> 17; prevented 3',
      ],
    })
  })

  it('renders Cutting Words and grapple escape rules in combat log views', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Lore Bard slips free.',
      dice_result: {
        type: 'grapple_escape',
        success: true,
        actor_roll: { total: 19 },
        source_roll: {
          total: 17,
          total_before_cutting_words: 20,
          cutting_words: {
            type: 'cutting_words',
            die: 'd8',
            roll: 3,
            context: 'ability_check',
            check_total_before: 20,
            check_total_after: 17,
            check_prevented: 3,
          },
        },
        cutting_words: {
          type: 'cutting_words',
          die: 'd8',
          roll: 3,
          context: 'ability_check',
          check_total_before: 20,
          check_total_after: 17,
          check_prevented: 3,
        },
      },
    })

    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: [
        'Grapple escape contest: actor 19 vs source 17; success',
        'Cutting Words d8=3: check 20 -> 17; prevented 3',
      ],
    })
  })

  it('renders Cutting Words attack prevention from reaction dice payloads', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Cutting Words ruins the attack.',
      dice_result: {
        type: 'reaction',
        reaction_type: 'cutting_words',
        cutting_words: { type: 'cutting_words', die: 'd8', roll: 6 },
        attack_total_before: 19,
        attack_total_after: 13,
        target_ac: 15,
        blocked_attack: true,
        damage_prevented: 8,
      },
    })

    expect(view.sections.find(section => section.kind === 'rules')?.items).toContain(
      'Cutting Words d8=6: attack 19 -> 13 vs AC15; hit blocked',
    )
  })

  it('renders immediate reaction effects as rule rows', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Smoke Sentinel raises a shield.',
      reaction_effect: {
        damage_prevented: 5,
        hp_before_reaction: 4,
        hp_after_reaction: 9,
        hp_restored: 5,
      },
      state_changes: ['Smoke Sentinel HP 4 -> 9（反应恢复 5）', '反应已用'],
    })

    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: ['Reaction: prevented 5 damage; restored 5 HP'],
    })
    expect(view.sections.find(section => section.kind === 'state')?.items).toEqual([
      'Smoke Sentinel HP 4 -> 9（反应恢复 5）',
      '反应已用',
    ])
  })

  it('renders Counterspell reaction effects with spell, slot, and check details', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Lyra shuts the spell down.',
      reaction_effect: {
        reaction_type: 'counterspell',
        spell_cancelled: true,
        countered_spell: 'Magic Missile',
        countered_spell_level: 1,
        slot_used: '3rd',
        slot_level: 3,
        check: {
          automatic: true,
          success: true,
        },
      },
    })

    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: ['Counterspell: Magic Missile cancelled; spell Lv1; slot 3rd; slot Lv3; automatic'],
    })
  })

  it('renders Counterspell check outcomes for higher-level spells', () => {
    const view = buildCombatLogView({
      role: 'player',
      log_type: 'combat',
      content: 'Lyra tries to unravel the archmage spell.',
      reaction_effect: {
        reaction_type: 'counterspell',
        spell_cancelled: false,
        countered_spell: 'Disintegrate',
        countered_spell_level: 6,
        slot_used: '3rd',
        slot_level: 3,
        check: {
          automatic: false,
          total: 14,
          dc: 16,
          success: false,
        },
      },
    })

    expect(view.sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: ['Counterspell: Disintegrate not cancelled; spell Lv6; slot 3rd; slot Lv3; check 14 vs DC16 failed'],
    })
  })

  it('summarizes multi-target result impacts without double-counting duplicated AoE payloads', () => {
    const targetResults = [
      {
        target_id: 'goblin-1',
        target_name: 'Goblin',
        is_enemy: true,
        damage: 12,
        new_hp: 0,
        save: { success: false },
      },
      {
        target_id: 'ally-1',
        target_name: 'Companion',
        is_enemy: false,
        damage: 6,
        new_hp: 8,
        save: { success: true },
      },
    ]

    expect(buildCombatResultImpactSummary({
      aoe_results: targetResults,
      target_results: targetResults,
    })).toEqual([
      { key: 'targets', label: '影响 2 个', tone: 'info', title: 'Goblin、Companion' },
      { key: 'enemies', label: '敌方 1', tone: 'good', title: 'Goblin' },
      { key: 'allies', label: '友方 1', tone: 'warning', title: 'Companion' },
      { key: 'damage', label: '总伤害 18', tone: 'bad', title: 'Goblin、Companion' },
      { key: 'save-failed', label: '豁免失败 1', tone: 'bad', title: 'Goblin、Companion' },
      { key: 'save-succeeded', label: '成功 1', tone: 'good', title: 'Goblin、Companion' },
      { key: 'downed', label: '倒下 1', tone: 'bad', title: 'Goblin' },
    ])
  })

  it('infers compact impact chips from multi-target HP state rows when result payloads are absent', () => {
    expect(buildCombatLogImpactSummary({
      state_changes: [
        'Goblin HP 12 -> 0',
        'Companion HP 14 -> 8',
        '动作已用',
      ],
    })).toEqual([
      {
        key: 'hp-updates',
        label: 'HP变化 2 项',
        tone: 'info',
        title: 'Goblin HP 12 -> 0；Companion HP 14 -> 8',
      },
      {
        key: 'downed',
        label: '倒下 1',
        tone: 'bad',
        title: 'Goblin HP 12 -> 0',
      },
    ])
  })
})


describe('AI command result summaries', () => {
  it.each([
    [{ reaction_type: 'decline' }, '指挥官突击：同伴放弃攻击'],
    [{ damage: null }, '指挥官突击：等待后续结算'],
    [{ damage: 12 }, '指挥官突击：同伴造成12点伤害'],
  ])('shows the independently resolved ally result', (effect, expected) => {
    const view = buildCombatLogView({ role: 'system', log_type: 'combat', content: '指挥官行动完成',
      dice_result: { commanders_result: { reaction_effect: effect } } })
    expect(view.sections.flatMap(section => section.items || [])).toContain(expected)
  })
})

it('retains independent ray hits, misses and target damage in replay logs', () => {
  const view = buildCombatLogView({ dice_result: { rays: [
    { index: 1, target_id: 'a', target_state: { target_name: '守卫' }, damage: 6,
      attack_roll: { d20: 16, attack_total: 21, target_ac: 15, hit: true } },
    { index: 2, target_id: 'b', target_state: { target_name: '盗贼' }, damage: 0,
      attack_roll: { d20: 1, attack_total: 6, target_ac: 15, hit: false, is_fumble: true } },
  ] } })
  const items = view.sections.find(section => section.kind === 'dice').items
  expect(items.some(text => text.includes('第1束 → 守卫') && text.includes('6点火焰伤害'))).toBe(true)
  expect(items.some(text => text.includes('第2束 → 盗贼') && text.includes('0点火焰伤害'))).toBe(true)
})

it('shows every AI ray from the saved spell dice instead of only the final attack', () => {
  const view = buildCombatLogView({ role: 'enemy', log_type: 'combat', content: '法师施放灼热射线',
    dice_result: { type: 'ai_spell', spell: { name: '灼热射线' }, damage: 6,
      dice: { rays: [
        { index: 1, target_id: 'a', target_state: { target_name: '战士' }, damage: 0,
          attack_roll: { d20: 10, attack_total: 16, target_ac: 20, hit: false } },
        { index: 2, target_id: 'b', target_state: { target_name: '牧师' }, damage: 6,
          attack_roll: { d20: 15, attack_total: 21, target_ac: 15, hit: true } },
        { index: 3, target_id: 'a', target_state: { target_name: '战士' }, damage: 0,
          attack_roll: { d20: 1, attack_total: 7, target_ac: 20, hit: false } },
      ] } } })
  const items = view.sections.find(section => section.kind === 'dice').items
  expect(items.some(text => text.includes('第1束 → 战士') && text.includes('0点火焰伤害'))).toBe(true)
  expect(items.some(text => text.includes('第2束 → 牧师') && text.includes('6点火焰伤害'))).toBe(true)
  expect(items.some(text => text.includes('第3束 → 战士') && text.includes('0点火焰伤害'))).toBe(true)
})

it('formats completed Counterspell modifiers together in the saved log', () => {
  const events = [{ kind: 'paid', spell_level: 3 }, {
    kind: 'resolved', total: 14, dc: 14, success: true, bardic_inspiration: { roll: 4 },
    cutting_words: [{ roll: 2 }, { roll: 3 }], cutting_words_reduction: 3,
  }]
  const log = buildCombatLogView({ dice_result: { type: 'instant_counterspell', events } })
  expect(log.sections.find(section => section.kind === 'rules')?.items).toEqual([
    '反制检定 13 + 诗人激励 4 − 切割之语 3（2、3 取最大） · 总值 14／DC 14 · 成功',
  ])
})
