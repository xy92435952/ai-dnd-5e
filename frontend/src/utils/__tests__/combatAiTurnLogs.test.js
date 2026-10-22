import { describe, expect, it } from 'vitest'
import { buildAiTurnDiceResult } from '../combatAiTurnLogs'
import { buildCombatLogView } from '../combatLog'

describe('combatAiTurnLogs', () => {
  it.each([
    [{ pending_movement: true }, '机动：等待斥候的移动结算'],
    [{ declined: true }, '机动：斥候放弃移动，保留反应'],
    [{ movement: { distance_ft: 15 } }, '机动：斥候移动15尺，消耗反应'],
  ])('shows AI maneuver movement state %j', (state, text) => {
    const dice = buildAiTurnDiceResult({ attack_result: { d20: 15, hit: true }, damage: 21,
      maneuver_effect: { name: 'maneuvering', beneficiary_name: '斥候', ...state } })
    const view = buildCombatLogView({ role: 'companion', log_type: 'combat', dice_result: dice })
    expect(view.sections.find(section => section.kind === 'dice').items).toContain(text)
  })
  it('keeps the final AI push effect in the readable dice log', () => {
    const maneuver = { name: 'pushing', distance_ft: 15, requested_distance_ft: 15,
      save: { total: 8, dc: 15, success: false }, hazards: [] }
    const dice = buildAiTurnDiceResult({ attack_result: { d20: 15, hit: true }, damage: 21, maneuver_effect: maneuver })
    expect(dice.maneuver_effect).toEqual(maneuver)
    const view = buildCombatLogView({ role: 'companion', log_type: 'combat', dice_result: dice })
    expect(view.sections.find(section => section.kind === 'dice').items.some(item => item.includes('15尺'))).toBe(true)
  })
  it('shows the second target sweep even when the first AI attack missed', () => {
    const sweeping = { target_id: 'second', target_name: '相邻敌人', damage_roll: { total: 3 }, total_damage: 1 }
    const dice = buildAiTurnDiceResult({ attack_result: { d20: 1, hit: false }, damage: 9,
      sweeping_attack: sweeping })
    expect(dice.sweeping_attack).toEqual(sweeping)
    const view = buildCombatLogView({ role: 'companion', log_type: 'combat', dice_result: dice })
    expect(view.sections.find(section => section.kind === 'dice').items)
      .toContain('横扫 相邻敌人：优势骰 3，实际伤害 1')
  })
  it('builds attack dice payloads for AI turn logs', () => {
    expect(buildAiTurnDiceResult({
      attack_result: {
        d20: 16,
        attack_total: 21,
        target_ac: 14,
        hit: true,
      },
      damage: 5,
      total_damage: 9,
      damage_roll: { notation: '1d6+2', rolls: [3], total: 5 },
      damage_type: 'piercing',
      damage_before_resistance: 18,
      damage_after_resistance: 9,
      resistance_applied: true,
      resistance_sources: ['piercing'],
      crit_extra: 4,
      sneak_attack: true,
      sneak_attack_damage: 4,
      extra_damage_notes: ['Sneak Attack +4'],
      weapon_resource: {
        consumed: true,
        resource_type: 'ammunition',
        weapon: 'Shortbow',
        ammo_remaining: 0,
      },
      tactical_decision: {
        role: 'striker',
        reason: 'focus wounded hero',
      },
    })).toEqual({
      attack: {
        d20: 16,
        attack_total: 21,
        target_ac: 14,
        hit: true,
      },
      damage: 5,
      total_damage: 9,
      damage_roll: { notation: '1d6+2', rolls: [3], total: 5 },
      damage_type: 'piercing',
      damage_before_resistance: 18,
      damage_after_resistance: 9,
      resistance_applied: true,
      resistance_sources: ['piercing'],
      crit_extra: 4,
      sneak_attack: true,
      sneak_attack_damage: 4,
      extra_damage_notes: ['Sneak Attack +4'],
      weapon_resource: {
        consumed: true,
        resource_type: 'ammunition',
        weapon: 'Shortbow',
        ammo_remaining: 0,
      },
      tactical_decision: {
        role: 'striker',
        reason: 'focus wounded hero',
      },
    })
  })

  it('preserves player attack-prepare payloads from dice_result', () => {
    const attackPrepare = {
      type: 'attack_prepare',
      actor_id: 'host-char',
      actor_name: 'Host Fighter',
      target_id: 'enemy-1',
      target_name: 'Clockwork Sentry',
      action_type: 'melee',
      attack: {
        d20: 18,
        attack_total: 23,
        target_ac: 13,
        hit: true,
      },
      hit: true,
      is_crit: false,
      damage_dice: '1d8+3',
    }

    expect(buildAiTurnDiceResult({
      dice_result: attackPrepare,
      special_action: { type: 'attack_prepare' },
      attack_result: { d20: 1, hit: false },
    })).toEqual(attackPrepare)
  })

  it('preserves movement payloads from dice_result', () => {
    const movement = {
      type: 'movement',
      entity_id: 'hero-1',
      entity_name: 'Scout Hero',
      from: { x: 5, y: 5 },
      to: { x: 6, y: 5 },
      movement_cost: 2,
      movement_path: [{ x: 6, y: 5 }],
    }

    expect(buildAiTurnDiceResult({
      dice_result: movement,
      special_action: { type: 'movement' },
    })).toEqual(movement)
  })

  it('preserves persisted AI spell dice payloads', () => {
    expect(buildAiTurnDiceResult({
      dice_result: {
        type: 'ai_spell',
        spell_name: 'Burning Hands',
        damage: 8,
      },
      tactical_decision: {
        role: 'blaster',
      },
      condition_end_saves: [{
        type: 'condition_end_save',
        condition: 'paralyzed',
        ended: true,
      }],
    })).toEqual({
      type: 'ai_spell',
      spell_name: 'Burning Hands',
      damage: 8,
      tactical_decision: {
        role: 'blaster',
      },
      condition_end_saves: [{
        type: 'condition_end_save',
        condition: 'paralyzed',
        ended: true,
      }],
    })
  })

  it('preserves player spell-confirm payloads from spell_result', () => {
    const spellResult = {
      dice: { notation: '3d4+3', rolls: [1, 2, 3], total: 9 },
      damage: 9,
      heal: 0,
      target_state: { target_id: 'enemy-1', hp_after: 3 },
    }

    expect(buildAiTurnDiceResult({
      spell_result: spellResult,
      concentration_effect_updates: [{
        caster_id: 'host-char',
        spell_name: 'Bless',
        ended: true,
      }],
    })).toEqual(spellResult)
  })

  it('preserves player spell-prepare payloads from dice_result', () => {
    const spellPrepare = {
      type: 'spell_prepare',
      actor_id: 'host-char',
      actor_name: 'Host Wizard',
      spell_name: 'Magic Missile',
      spell_level: 1,
      spell_type: 'damage',
      damage_dice: '3d4+3',
      save_type: null,
      save_dc: null,
      target_count: 1,
      spell_attack_required: false,
    }

    expect(buildAiTurnDiceResult({
      dice_result: spellPrepare,
      special_action: { type: 'spell_prepare' },
    })).toEqual(spellPrepare)
  })

  it('preserves player divine smite payloads from dice_result', () => {
    const smiteResult = {
      type: 'divine_smite',
      slot_level: 1,
      dice: '2d8',
      damage: 9,
      roll: { notation: '2d8', rolls: [4, 5], total: 9 },
      target_state: { target_id: 'enemy-1', hp_after: 3 },
      remaining_slots: { '1st': 0 },
    }

    expect(buildAiTurnDiceResult({
      dice_result: smiteResult,
      special_action: {
        type: 'divine_smite',
        damage: 9,
      },
    })).toEqual(smiteResult)
  })

  it('preserves player class feature payloads from dice_result', () => {
    const classFeatureResult = {
      type: 'class_feature',
      feature: 'second_wind',
      dice_roll: { faces: 10, result: 5, label: 'Second Wind' },
      target_state: { target_id: 'host-char', hp_current: 10 },
      class_resources: { second_wind_used: true },
      turn_state: { bonus_action_used: true },
    }

    expect(buildAiTurnDiceResult({
      dice_result: classFeatureResult,
      special_action: {
        type: 'class_feature',
        feature: 'second_wind',
      },
    })).toEqual(classFeatureResult)
  })

  it('preserves player maneuver payloads from dice_result', () => {
    const maneuverResult = {
      type: 'maneuver',
      maneuver: 'trip',
      superiority_die_roll: 5,
      superiority_die: 'd8',
      dice_remaining: 0,
      actor_id: 'host-char',
      actor_name: 'Host Fighter',
      target_id: 'enemy-1',
      target_name: 'Clockwork Sentry',
      tripped: true,
      extra_damage: 5,
      target_state: {
        target_id: 'enemy-1',
        target_name: 'Clockwork Sentry',
        conditions: ['prone'],
      },
      class_resources: { superiority_dice_remaining: 0 },
    }

    expect(buildAiTurnDiceResult({
      dice_result: maneuverResult,
      special_action: {
        type: 'maneuver',
        maneuver: 'trip',
      },
    })).toEqual(maneuverResult)
  })

  it('preserves player contested-check payloads from dice_result', () => {
    const grappleResult = {
      type: 'grapple',
      success: true,
      attacker_name: 'Host Fighter',
      target_id: 'enemy-1',
      target_name: 'Clockwork Sentry',
      attacker_roll: { skill: 'Athletics', total: 18 },
      target_roll: { skill: 'Athletics', total: 10 },
      condition_result: { condition: 'grappled', applied: true, immune: false },
      target_state: {
        target_id: 'enemy-1',
        target_name: 'Clockwork Sentry',
        conditions: ['grappled'],
      },
      turn_state: { attacks_made: 1, attacks_max: 2 },
    }
    const escapeResult = {
      type: 'grapple_escape',
      success: true,
      attacker_name: 'Host Fighter',
      source_id: 'enemy-1',
      source_name: 'Clockwork Sentry',
      target_state: {
        target_id: 'host-char',
        target_name: 'Host Fighter',
        conditions: [],
      },
      condition_result: { condition: 'grappled', applied: false, removed: true, immune: false },
      turn_state: { action_used: true },
    }

    expect(buildAiTurnDiceResult({
      dice_result: grappleResult,
      special_action: { type: 'grapple' },
    })).toEqual(grappleResult)
    expect(buildAiTurnDiceResult({
      dice_result: escapeResult,
      special_action: { type: 'grapple_escape' },
    })).toEqual(escapeResult)
  })

  it('preserves player death-save payloads from websocket fields', () => {
    const deathSaveResult = {
      type: 'death_save',
      character_id: 'guest-char',
      character_name: 'Guest Wizard',
      d20: 20,
      outcome: 'revive',
      revived: true,
      hp_current: 1,
      target_state: {
        target_id: 'guest-char',
        target_name: 'Guest Wizard',
        hp_current: 1,
        death_saves: { successes: 0, failures: 0, stable: false },
      },
    }

    expect(buildAiTurnDiceResult({
      death_save: deathSaveResult,
      dice_result: { type: 'wrapped_wrong_payload' },
    })).toEqual(deathSaveResult)
    expect(buildAiTurnDiceResult({
      dice_result: deathSaveResult,
      special_action: { type: 'death_save' },
    })).toEqual(deathSaveResult)
  })

  it('preserves ready-action declaration payloads from websocket dice fields', () => {
    const readyDeclaration = {
      type: 'ready_action_declared',
      ready_action: {
        type: 'ready_action',
        actor_id: 'host-char',
        actor_name: 'Host Fighter',
        target_id: 'enemy-1',
        target_name: 'Clockwork Sentry',
        action_type: 'attack',
        trigger: 'target_moves',
        condition_text: 'When the sentry moves, attack.',
      },
    }

    expect(buildAiTurnDiceResult({
      dice_result: readyDeclaration,
      special_action: { type: 'ready_action_declared' },
    })).toEqual(readyDeclaration)
    expect(buildAiTurnDiceResult({
      dice_result: {
        type: 'ready_action_declared',
        ready_action: {
          type: 'ready_action',
          redacted: true,
          visibility: 'other_character',
          actor_id: 'host-char',
          actor_name: 'Host Fighter',
        },
      },
    })).toEqual({
      type: 'ready_action_declared',
      ready_action: {
        type: 'ready_action',
        redacted: true,
        visibility: 'other_character',
        actor_id: 'host-char',
        actor_name: 'Host Fighter',
      },
    })
  })

  it('preserves voluntary concentration-end payloads from websocket dice fields', () => {
    const concentrationEnd = {
      type: 'concentration_end',
      actor_id: 'host-char',
      actor_name: 'Host Wizard',
      concentration_ended: true,
      concentration_spell_name: null,
      ready_action_failed: {
        type: 'ready_action_failed',
        redacted: true,
        visibility: 'other_character',
        actor_id: 'host-char',
        actor_name: 'Host Wizard',
      },
      actor_state: {
        target_id: 'host-char',
        concentration: null,
      },
    }

    expect(buildAiTurnDiceResult({
      dice_result: concentrationEnd,
      special_action: { type: 'concentration_end' },
    })).toEqual(concentrationEnd)
  })

  it('preserves manual condition update payloads from websocket dice fields', () => {
    const conditionUpdate = {
      type: 'condition_update',
      condition: 'blessed',
      condition_action: 'add',
      condition_result: {
        condition: 'blessed',
        condition_action: 'add',
        applied: true,
        removed: false,
        immune: false,
        target_id: 'guest-char',
        target_name: 'Guest Wizard',
      },
      target_id: 'guest-char',
      target_name: 'Guest Wizard',
      target_state: {
        target_id: 'guest-char',
        target_name: 'Guest Wizard',
        conditions: ['blessed'],
        condition_durations: { blessed: 2 },
      },
    }

    expect(buildAiTurnDiceResult({
      dice_result: conditionUpdate,
      special_action: { type: 'condition_update' },
    })).toEqual(conditionUpdate)
  })

  it('preserves reaction payloads from websocket dice fields', () => {
    const reactionResult = {
      type: 'reaction',
      reaction_type: 'shield',
      damage_prevented: 5,
      hp_before_reaction: 4,
      hp_after_reaction: 9,
      slot_used: '1st',
    }

    expect(buildAiTurnDiceResult({
      dice_result: reactionResult,
      special_action: { type: 'reaction' },
    })).toEqual(reactionResult)
  })

  it('preserves enemy inspect payloads from websocket dice fields', () => {
    const inspectResult = {
      type: 'enemy_inspect',
      actor_id: 'scout-1',
      target_id: 'enemy-1',
      skill: 'investigation',
      dc: 12,
      check: { total: 19, success: true },
      revealed_stats: ['actions'],
    }

    expect(buildAiTurnDiceResult({
      dice_result: inspectResult,
      special_action: { type: 'enemy_inspect' },
    })).toEqual(inspectResult)
  })

  it('preserves resolved lair and legendary action payloads', () => {
    const lairAction = {
      type: 'lair_action',
      action_id: 'seismic-pulse',
      target_results: [{ target_id: 'hero-1', damage: 8 }],
    }
    const legendaryAction = {
      type: 'legendary_action',
      action_id: 'tail',
      attack: { hit: true, attack_total: 18, target_ac: 14 },
    }

    expect(buildAiTurnDiceResult({ lair_action: lairAction })).toBe(lairAction)
    expect(buildAiTurnDiceResult({ legendary_action: legendaryAction })).toBe(legendaryAction)
  })
})


describe('AI commanded attacks', () => {
  const commanders = { actor_id: 'ally', reaction_effect: { damage: 12 }, narration: 'command' }
  it('keeps own attack separate from the commanded reaction', () => {
    const own = { d20: 15, hit: true }
    expect(buildAiTurnDiceResult({ attack_result: own, damage: 9, commanders_result: commanders }))
      .toMatchObject({ attack: own, damage: 9, commanders_result: commanders })
  })
  it('keeps a level three commander result with no remaining own attack', () => {
    expect(buildAiTurnDiceResult({ attack_result: {}, commanders_result: commanders, dice_result: { commanders_result: commanders } }))
      .toEqual({ commanders_result: commanders })
  })
  it('keeps the websocket dice payload when the source misses', () => {
    const dice = { attack: { d20: 1, hit: false }, damage: 0, commanders_result: commanders }
    expect(buildAiTurnDiceResult({ dice_result: dice })).toEqual(dice)
    expect(buildAiTurnDiceResult({ dice_result: dice, attack_result: dice.attack, damage: 0 })).toEqual(dice)
  })
})


it('keeps an automatically completed command in the first declaration response', () => {
  const summary = { actor_id: 'ally', reaction_effect: { damage: 12 } }
  expect(buildAiTurnDiceResult({ dice_result: { type: 'maneuver', maneuver: 'commanders' }, commanders_result: summary }))
    .toMatchObject({ type: 'maneuver', maneuver: 'commanders', commanders_result: summary })
})


it.each(['http', 'stored', 'after_surge'])('retains the War Magic bonus attack in %s logs', mode => {
  const bonus = { attack: { d20: 14, hit: mode !== 'stored' }, damage: mode === 'stored' ? 0 : 7 }
  const result = mode === 'stored' ? { dice_result: { war_magic_attack: bonus } }
    : { attack_result: { d20: 15, hit: true }, damage: mode === 'after_surge' ? 21 : 7, war_magic_attack: bonus }
  const dice = buildAiTurnDiceResult(result)
  expect(dice.war_magic_attack).toEqual(bonus)
  const view = buildCombatLogView({ log_type: 'combat', dice_result: dice })
  expect(view.sections.find(section => section.kind === 'dice').items)
    .toContain(`战争魔法（附赠动作）：${mode === 'stored' ? '未命中' : '命中，造成7点伤害'}`)
})
