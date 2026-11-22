import { describe, expect, it, vi } from 'vitest'
import {
  applyCombatSessionSnapshot,
  getPendingReactionPrompt,
  mergeCombatSessionLogs,
  resolveCombatReactionPrompt,
} from '../combatSession'
import { buildCombatLogView } from '../combatLog'

describe('applyCombatSessionSnapshot', () => {
  it.each([false, true])('keeps local AI actions before a later identified spell as snapshots catch up (%s)', partial => {
    const older = { id: 'old-result', role: 'player', content: '毒液喷射：豁免成功，伤害0。', log_type: 'combat', created_at: '2026-11-09T05:56:32' }
    const dodges = ['十尺目标', '十五尺目标'].map((name, index) => ({ id: `log-dodge-${index}`,
      role: `companion_${name}`, content: `${name}采取闪避动作。`, log_type: 'combat', created_at: '2026-11-09T14:16:00+08:00' }))
    const prepared = { id: 'new-prepare', role: 'player', content: '准备毒液喷射。', log_type: 'combat', created_at: '2026-11-09T06:17:12.340793' }
    const newer = { ...older, id: 'new-result', created_at: '2026-11-09T06:17:12.831560' }
    const local = [older, ...dodges, { ...prepared, _awaitingSnapshot: true }, { ...newer, _awaitingSnapshot: true }]
    const firstSnapshot = partial ? [older, prepared] : [older, prepared, newer]
    const first = mergeCombatSessionLogs(firstSnapshot, local)
    expect(first.map(row => row.id)).toEqual(['old-result', 'log-dodge-0', 'log-dodge-1', 'new-prepare', 'new-result'])
    const settled = mergeCombatSessionLogs([older, prepared, newer], first)
    expect(settled).toEqual([older, ...dodges, prepared, newer])
    expect(mergeCombatSessionLogs([older, prepared, newer], settled)).toEqual(settled)
  })

  it.each([false, true])('restores the current recipient of a paid Agathys choice regardless of reaction use (%s)', reactionUsed => {
    const prompt = { trigger: 'temporary_hp_choice', pending_reaction_id: 'agathys', combat_id: 'battle',
      reactor_character_id: 'mage', target_id: 'mage', old_temporary_hp: 12, new_temporary_hp: 5,
      old_source_name: '振奋', options: [{ type: 'temporary_hp_replace', label: '接受艾嘉西斯之铠：5点临时生命' }] }
    const setters = createSetters()
    const combatData = { turn_order: [{ character_id: 'fighter' }], turn_states: {
      fighter: {}, mage: { reaction_used: reactionUsed, pending_temporary_hp_choice: prompt },
    } }
    const sessionData = { player: { id: 'fighter' }, companions: [{ id: 'mage' }],
      controlled_character_ids: ['fighter', 'mage'] }
    const result = applyCombatSessionSnapshot({ combatData, sessionData, ...setters })
    expect(result.playerId).toBe('mage')
    expect(result.pendingReaction).toEqual(prompt)
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(prompt)
    applyCombatSessionSnapshot({ combatData, sessionData: { ...sessionData,
      controlled_character_ids: ['fighter'] }, ...setters })
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(null)
    delete combatData.turn_states.mage.pending_temporary_hp_choice
    expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('fighter')
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(null)
  })
  it('does not construct a temporary HP choice from a private continuation frame', () => {
    expect(getPendingReactionPrompt({ pending_temporary_hp_resolution: {
      recipient_id: 'mage', grant: { kind: 'armor_of_agathys', amount: 5 },
    } }, 'mage')).toBeNull()
  })
  it.each(['pending_spell_reaction', 'pending_indomitable', 'pending_attack_reaction'])(
    'selects the owned %s while the original hit waits, then returns to its attacker', key => {
      const prompt = { trigger: key === 'pending_spell_reaction' ? 'spell_cast' : key === 'pending_indomitable'
        ? 'failed_saving_throw' : 'incoming_attack', pending_reaction_id: 'child',
      reactor_character_id: 'peer', caster_id: 'enemy', can_react: true, options: [] }
      const setters = createSetters()
      const combatData = { turn_order: [{ character_id: 'attacker' }], turn_states: {
        attacker: { reaction_used: true, pending_attack: { hit: true, pending_save: true, pending_retaliation: true } },
        peer: { [key]: prompt },
      } }
      const sessionData = { player: { id: 'attacker' }, companions: [{ id: 'peer' }],
        controlled_character_ids: ['attacker', 'peer'] }
      const result = applyCombatSessionSnapshot({ combatData, sessionData, ...setters })
      expect(result.playerId).toBe('peer')
      expect(result.pendingReaction.pending_reaction_id).toBe('child')
      expect(applyCombatSessionSnapshot({ combatData, sessionData: { ...sessionData,
        controlled_character_ids: ['attacker'] }, ...setters }).playerId).toBe('attacker')
      expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(null)
      delete combatData.turn_states.peer[key]
      delete combatData.turn_states.attacker.pending_attack
      expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('attacker')
      expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(null)
    },
  )
  it.each([false, true])('restores the next paid ray independently of reaction usage (%s)', reactionUsed => {
    const prompt = { trigger: 'ray_target_choice', pending_reaction_id: 'ray-next', can_react: true,
      options: [{ type: 'ray_target', target_id: 'enemy' }], ray_progress: { current: 2, total: 3 } }
    const setters = createSetters()
    const combatData = { turn_order: [{ character_id: 'ally' }], turn_states: {
      wizard: { reaction_used: reactionUsed, pending_spell: { pending_spell_id: 'cast' }, pending_attack_reaction: prompt },
    } }
    const sessionData = { player: { id: 'ally' }, companions: [{ id: 'wizard' }], controlled_character_ids: ['ally', 'wizard'] }
    const result = applyCombatSessionSnapshot({ combatData, sessionData, ...setters })
    expect(result.playerId).toBe('wizard')
    expect(result.pendingReaction).toEqual({ ...prompt, reactor_character_id: 'wizard' })
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(result.pendingReaction)
    applyCombatSessionSnapshot({ combatData, sessionData: { ...sessionData, controlled_character_ids: ['ally'] }, ...setters })
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(null)
  })
  it('restores an opportunity trigger even if only ignoring it remains available', () => {
    const prompt = { trigger: 'opportunity_attack_offer', pending_reaction_id: 'opportunity-1', options: [] }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_opportunity_trigger: prompt }, 'hero'))
      .toEqual({ ...prompt, reactor_character_id: 'hero' })
  })
  it('restores post-roll Precision after the readied attack has already spent the reaction', () => {
    const prompt = { trigger: 'weapon_attack_roll', pending_reaction_id: 'precision-ready',
      attack_result: { attack_total: 17, target_ac: 20 }, can_react: true, options: [] }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_movement_maneuver: prompt }, 'hero'))
      .toEqual({ ...prompt, reactor_character_id: 'hero' })
  })
  it('restores a Ready trigger even when only ignoring the opportunity remains legal', () => {
    const prompt = { trigger: 'readied_attack', pending_reaction_id: 'ready-1', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_ready_trigger: prompt }, 'hero')).toEqual(prompt)
  })
  it('restores Protection before a roll, including the decline path if eligibility changed', () => {
    const prompt = { trigger: 'ally_attack_declared', pending_reaction_id: 'guard-1', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_protection: prompt }, 'hero')).toEqual(prompt)
  })
  it('restores the companion-owned Commanders Strike choice even if only decline remains', () => {
    const prompt = { trigger: 'commanders_strike', pending_reaction_id: 'command-1', reactor_character_id: 'ally' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_commanders_attack: prompt }, 'ally')).toEqual(prompt)
  })
  it('restores a saved riposte so a no-longer-eligible character can still decline', () => {
    const prompt = { trigger: 'melee_attack_missed', pending_reaction_id: 'miss-1', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_riposte: prompt }, 'hero')).toEqual(prompt)
  })
  it('restores a reaction spell save after the attacker has spent its reaction', () => {
    const prompt = { trigger: 'reaction_saving_throw', pending_reaction_id: 'rebuke-save', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_reaction_save: prompt }, 'hero')).toEqual(prompt)
  })
  it('restores a maneuver saving throw choice independently of the reaction budget', () => {
    const prompt = { trigger: 'maneuver_saving_throw', pending_reaction_id: 'save-trip', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_maneuver_save: prompt }, 'hero')).toEqual(prompt)
  })
  it('restores a pending attack maneuver even with the reaction already used', () => {
    const prompt = { trigger: 'weapon_attack_roll', pending_reaction_id: 'precision-1', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_attack: { hit: false, maneuver_prompt: prompt } }, 'hero')).toEqual(prompt)
  })
  it('restores a failed-save choice even after the reaction was already used', () => {
    const pending = { trigger: 'failed_saving_throw', pending_reaction_id: 'save-1', reactor_character_id: 'hero' }
    expect(getPendingReactionPrompt({ reaction_used: true, pending_indomitable: pending }, 'hero')).toEqual(pending)
  })
  it('selects the owned unfinished hit and restores the saved smite window', () => {
    const setters = createSetters({ setSmitePrompt: vi.fn() })
    const combatData = { turn_order: [{ character_id: 'wizard' }], turn_states: {
      paladin: { pending_attack: { hit: true } },
      wizard: { pending_spell_reaction: { trigger: 'spell_cast' } },
    } }
    const sessionData = { player: { id: 'wizard' }, companions: [{ id: 'paladin' }],
      controlled_character_ids: ['wizard', 'paladin'] }
    expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('paladin')
    expect(setters.setSmitePrompt).toHaveBeenLastCalledWith(null)
    combatData.turn_order = [{ character_id: 'paladin' }]
    combatData.turn_states = { paladin: { pending_smite: { target_id: 'enemy', is_crit: true, used: false } } }
    applyCombatSessionSnapshot({ combatData, sessionData, ...setters })
    expect(setters.setSmitePrompt).toHaveBeenLastCalledWith(expect.objectContaining({ show: true, targetId: 'enemy', isCrit: true }))
    combatData.turn_states.paladin.pending_smite.used = true
    applyCombatSessionSnapshot({ combatData, sessionData, ...setters })
    expect(setters.setSmitePrompt).toHaveBeenLastCalledWith(null)
  })

  it('follows the second controlled hero and clears the previous spellcaster resources', () => {
    const setters = createSetters()
    const result = applyCombatSessionSnapshot({
      combatData: { current_turn_index: 0, turn_order: [{ character_id: 'fighter', is_player: true }] },
      sessionData: {
        player: { id: 'wizard', char_class: 'Wizard', spell_slots: { '1st': 2 } },
        companions: [{ id: 'fighter', char_class: 'Fighter', level: 2 }],
        controlled_character_ids: ['wizard', 'fighter'],
      },
      ...setters,
    })
    expect(result.playerId).toBe('fighter')
    expect(setters.setPlayerClass).toHaveBeenCalledWith('Fighter')
    expect(setters.setPlayerSpellSlots).toHaveBeenCalledWith({})
    expect(setters.setPlayerKnownSpells).toHaveBeenCalledWith([])
    expect(setters.setPlayerSubclassEffects).toHaveBeenCalledWith({})
  })

  it('selects an owned reactor before the active actor, and clears the actor after control is lost', () => {
    const setters = createSetters()
    const combatData = {
      turn_order: [{ character_id: 'fighter', is_player: true }],
      turn_states: { wizard: { pending_spell_reaction: { trigger: 'spell_cast', caster_id: 'enemy' } } },
    }
    const sessionData = {
      player: { id: 'fighter' }, companions: [{ id: 'wizard', spell_slots: { '3rd': 1 } }],
      controlled_character_ids: ['fighter', 'wizard'],
    }
    expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('wizard')
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(expect.objectContaining({ reactor_character_id: 'wizard' }))
    expect(applyCombatSessionSnapshot({ combatData, sessionData: { ...sessionData, controlled_character_ids: [] }, ...setters }).playerId).toBeUndefined()
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(null)
    expect(setters.setTurnState).toHaveBeenLastCalledWith(null)
  })

  it('restores the controlled hazard reactor before a weapon hit awaiting forced movement', () => {
    const setters = createSetters()
    const hazard = {
      trigger: 'hazard_absorb', pending_reaction_id: 'saved-contact',
      reactor_character_id: 'ward', target_id: 'ward', can_react: true,
      options: [{ type: 'absorb_elements', spell_slot_level: 3 }],
    }
    const combatData = {
      turn_order: [{ character_id: 'fighter', is_player: true }],
      turn_states: {
        fighter: { pending_attack: { hit: true, pending_save: false, pending_pushing: true } },
        ward: { pending_attack_reaction: hazard },
      },
    }
    const sessionData = {
      player: { id: 'fighter' }, companions: [{ id: 'ward' }],
      controlled_character_ids: ['fighter', 'ward'],
    }
    expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('ward')
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(expect.objectContaining({
      reactor_character_id: 'ward', pending_reaction_id: 'saved-contact',
      options: [expect.objectContaining({ type: 'absorb_elements', spell_slot_level: 3 })],
    }))
  })

  function createSetters(overrides = {}) {
    return {
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLairActionPrompt: vi.fn(),
      setLegendaryActionPrompt: vi.fn(),
      setLogs: vi.fn(),
      ...overrides,
    }
  }

  it('syncs combat, player fields, turn state, and combat logs', () => {
    const setters = {
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLogs: vi.fn(),
    }
    const combatData = {
      turn_order: [
        { character_id: 'char-1', name: 'Tester', is_player: true },
      ],
      turn_states: {
        'char-1': { action_used: false },
      },
    }
    const sessionData = {
      player: {
        id: 'char-1',
        spell_slots: { '1st': 2 },
        known_spells: ['Magic Missile'],
        cantrips: ['Fire Bolt'],
        char_class: 'Wizard',
        level: 3,
        class_resources: { arcane_recovery_used: false },
        subclass: 'Evocation',
        derived: { subclass_effects: { sculpt_spells: true } },
      },
      logs: [
        { log_type: 'combat', content: '战斗日志' },
        { log_type: 'narrative', content: '剧情日志' },
        { log_type: 'system', content: '系统日志' },
      ],
    }

    const result = applyCombatSessionSnapshot({ combatData, sessionData, ...setters })

    expect(setters.setCombat).toHaveBeenCalledWith(combatData)
    expect(setters.setSession).toHaveBeenCalledWith(sessionData)
    expect(setters.setPlayerId).toHaveBeenCalledWith('char-1')
    expect(setters.setPlayerSpellSlots).toHaveBeenCalledWith({ '1st': 2 })
    expect(setters.setPlayerClass).toHaveBeenCalledWith('Wizard')
    expect(setters.setTurnState).toHaveBeenCalledWith({ action_used: false })
    expect(setters.setReactionPrompt).toHaveBeenCalledWith(null)
    const syncLogs = setters.setLogs.mock.calls[0][0]
    expect(syncLogs([])).toEqual([
      { log_type: 'combat', content: '战斗日志' },
      { log_type: 'system', content: '系统日志' },
    ])
    expect(result.playerId).toBe('char-1')
    expect(result.playerEntry).toEqual({ character_id: 'char-1', name: 'Tester', is_player: true })
    expect(result.pendingReaction).toBeNull()
  })

  it('keeps local immediate combat logs while syncing a backend snapshot', () => {
    const localReactionLog = {
      id: 'log-123-0.4',
      role: 'player',
      content: "Tester's Cutting Words reduces the damage roll.",
      log_type: 'combat',
      reaction_effect: {
        damage_roll_before: 8,
        damage_roll_after: 5,
        damage_prevented: 3,
      },
    }

    expect(mergeCombatSessionLogs([], [localReactionLog])).toEqual([localReactionLog])
    expect(mergeCombatSessionLogs([
      { id: 7, role: 'system', content: '系统日志', log_type: 'system' },
    ], [localReactionLog])).toEqual([
      { id: 7, role: 'system', content: '系统日志', log_type: 'system' },
      localReactionLog,
    ])
  })

  it('deduplicates a local reaction log once the persisted snapshot catches up', () => {
    const persistedReactionLog = {
      id: 7,
      role: 'player',
      content: "Tester's Cutting Words reduces the damage roll.",
      log_type: 'combat',
      dice_result: {
        type: 'reaction',
        reaction_type: 'cutting_words_damage',
        damage_roll_before: 8,
        damage_roll_after: 5,
        damage_prevented: 3,
      },
    }
    const localReactionLog = {
      id: 'log-123-0.4',
      role: 'player',
      content: "Tester's Cutting Words reduces the damage roll.",
      log_type: 'combat',
      dice_result: {
        type: 'reaction',
        reaction_type: 'cutting_words_damage',
        damage_roll_before: 8,
        damage_roll_after: 5,
        damage_prevented: 3,
      },
    }

    expect(mergeCombatSessionLogs([persistedReactionLog], [localReactionLog])).toEqual([
      persistedReactionLog,
    ])
  })

  it('restores persisted attack modifier source logs after a combat reload', () => {
    const setters = createSetters()
    const combatData = {
      turn_order: [
        { character_id: 'char-1', name: 'Tester', is_player: true },
      ],
      turn_states: {
        'char-1': { action_used: false },
      },
    }
    const sessionData = {
      player: { id: 'char-1', char_class: 'Fighter', level: 3 },
      logs: [
        {
          id: 'persisted-dodge-log',
          role: 'enemy',
          content: 'Dodge Pressure Duelist misses the guarded hero.',
          log_type: 'combat',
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
        },
      ],
    }

    applyCombatSessionSnapshot({ combatData, sessionData, ...setters })

    const syncLogs = setters.setLogs.mock.calls[0][0]
    const restoredLogs = syncLogs([])
    expect(restoredLogs).toHaveLength(1)
    expect(buildCombatLogView(restoredLogs[0]).sections.find(section => section.kind === 'rules')).toEqual({
      kind: 'rules',
      label: '规则',
      items: [
        '未命中 · 11 vs AC16',
        '劣势',
        '劣势: 目标闪避',
      ],
    })
  })

  it('returns the current controlled player entry instead of the first player in initiative', () => {
    const setters = {
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLogs: vi.fn(),
    }
    const combatData = {
      turn_order: [
        { character_id: 'host-char', name: 'Host Hero', is_player: true, initiative: 18, d20: 17 },
        { character_id: 'guest-char', name: 'Guest Hero', is_player: true, initiative: 12, d20: 11 },
      ],
      turn_states: {
        'guest-char': { action_used: false },
      },
    }
    const sessionData = {
      player: { id: 'guest-char', char_class: 'Wizard', level: 1 },
      logs: [],
    }

    const result = applyCombatSessionSnapshot({ combatData, sessionData, ...setters })

    expect(setters.setTurnState).toHaveBeenCalledWith({ action_used: false })
    expect(setters.setReactionPrompt).toHaveBeenCalledWith(null)
    expect(result.playerId).toBe('guest-char')
    expect(result.playerEntry).toEqual({
      character_id: 'guest-char',
      name: 'Guest Hero',
      is_player: true,
      initiative: 12,
      d20: 11,
    })
  })

  it('restores a pending attack reaction prompt for the controlled player', () => {
    const setters = {
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLogs: vi.fn(),
    }
    const pending = {
      trigger: 'incoming_attack',
      attacker_id: 'enemy-1',
      attacker_name: 'Orc',
      available_reactions: [{ type: 'shield' }],
    }

    const result = applyCombatSessionSnapshot({
      combatData: {
        turn_order: [{ character_id: 'char-1', is_player: true }],
        turn_states: {
          'char-1': { pending_attack_reaction: pending },
        },
      },
      sessionData: { player: { id: 'char-1' }, logs: [] },
      ...setters,
    })

    expect(setters.setReactionPrompt).toHaveBeenCalledWith({
      ...pending,
      reactor_character_id: 'char-1',
      target_id: 'enemy-1',
    })
    expect(result.pendingReaction).toEqual({
      ...pending,
      reactor_character_id: 'char-1',
      target_id: 'enemy-1',
    })
  })

  it('restores the controlled player pending reaction even during an enemy turn reload', () => {
    const setters = {
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLogs: vi.fn(),
    }
    const pending = {
      trigger: 'incoming_attack',
      attacker_id: 'enemy-1',
      reactor_character_id: 'guest-char',
      available_reactions: [{ type: 'hellish_rebuke' }],
    }

    const result = applyCombatSessionSnapshot({
      combatData: {
        current_turn_index: 0,
        turn_order: [
          { character_id: 'enemy-1', is_enemy: true },
          { character_id: 'guest-char', is_player: true },
        ],
        turn_states: {
          'enemy-1': { action_used: true },
          'guest-char': { pending_attack_reaction: pending },
        },
      },
      sessionData: { player: { id: 'guest-char' }, logs: [] },
      ...setters,
    })

    expect(setters.setTurnState).toHaveBeenCalledWith({ pending_attack_reaction: pending })
    expect(setters.setReactionPrompt).toHaveBeenCalledWith({
      ...pending,
      target_id: 'enemy-1',
    })
    expect(result.pendingReaction).toEqual({
      ...pending,
      target_id: 'enemy-1',
    })
  })

  it('clears stale local reaction prompts when the refreshed controlled state has no pending reaction', () => {
    const setters = {
      setCombat: vi.fn(),
      setSession: vi.fn(),
      setPlayerId: vi.fn(),
      setPlayerSpellSlots: vi.fn(),
      setPlayerKnownSpells: vi.fn(),
      setPlayerCantrips: vi.fn(),
      setPlayerClass: vi.fn(),
      setPlayerLevel: vi.fn(),
      setClassResources: vi.fn(),
      setPlayerSubclass: vi.fn(),
      setPlayerSubclassEffects: vi.fn(),
      setTurnState: vi.fn(),
      setReactionPrompt: vi.fn(),
      setLogs: vi.fn(),
    }

    const result = applyCombatSessionSnapshot({
      combatData: {
        current_turn_index: 0,
        turn_order: [
          { character_id: 'enemy-1', is_enemy: true },
          { character_id: 'guest-char', is_player: true },
        ],
        turn_states: {
          'enemy-1': { action_used: true },
          'guest-char': { reaction_used: true },
        },
      },
      sessionData: { player: { id: 'guest-char' }, logs: [] },
      ...setters,
    })

    expect(setters.setTurnState).toHaveBeenCalledWith({ reaction_used: true })
    expect(setters.setReactionPrompt).toHaveBeenCalledWith(null)
    expect(result.pendingReaction).toBeNull()
  })

  it('clears stale local boss control prompts when refreshed combat has no prompt', () => {
    const setters = createSetters()

    const result = applyCombatSessionSnapshot({
      combatData: {
        current_turn_index: 0,
        turn_order: [{ character_id: 'enemy-1', is_enemy: true }],
        turn_states: { 'char-1': { action_used: false } },
      },
      sessionData: { player: { id: 'char-1' }, logs: [] },
      ...setters,
    })

    expect(setters.setLairActionPrompt).toHaveBeenCalledWith(null)
    expect(setters.setLegendaryActionPrompt).toHaveBeenCalledWith(null)
    expect(result.lairActionPrompt).toBeNull()
    expect(result.legendaryActionPrompt).toBeNull()
  })

  it('restores a lair action prompt from combat snapshot and suppresses legendary prompt', () => {
    const setters = createSetters()
    const lairPrompt = {
      trigger: 'lair_action',
      source_id: 'dragon-lair',
      actions: [{ id: 'quake', name: 'Quake' }],
    }
    const legendaryPrompt = {
      trigger: 'legendary_action',
      actor_id: 'dragon',
      actions: [{ id: 'tail', name: 'Tail Attack' }],
    }

    const result = applyCombatSessionSnapshot({
      combatData: {
        turn_order: [],
        turn_states: {},
        lair_action_prompt: lairPrompt,
        legendary_action_prompt: legendaryPrompt,
      },
      sessionData: { player: null, logs: [] },
      ...setters,
    })

    expect(setters.setLairActionPrompt).toHaveBeenCalledWith(lairPrompt)
    expect(setters.setLegendaryActionPrompt).toHaveBeenCalledWith(null)
    expect(result.lairActionPrompt).toBe(lairPrompt)
    expect(result.legendaryActionPrompt).toBeNull()
  })

  it('restores a legendary action prompt from combat snapshot when no lair prompt is active', () => {
    const setters = createSetters()
    const legendaryPrompt = {
      trigger: 'legendary_action',
      actor_id: 'dragon',
      actions: [{ id: 'tail', name: 'Tail Attack' }],
    }

    const result = applyCombatSessionSnapshot({
      combatData: {
        turn_order: [],
        turn_states: {},
        legendary_action_prompt: legendaryPrompt,
      },
      sessionData: { player: null, logs: [] },
      ...setters,
    })

    expect(setters.setLairActionPrompt).toHaveBeenCalledWith(null)
    expect(setters.setLegendaryActionPrompt).toHaveBeenCalledWith(legendaryPrompt)
    expect(result.lairActionPrompt).toBeNull()
    expect(result.legendaryActionPrompt).toBe(legendaryPrompt)
  })

  it('restores a pending spell reaction prompt and keeps backend reactor id', () => {
    const prompt = getPendingReactionPrompt({
      pending_spell_reaction: {
        trigger: 'spell_cast',
        caster_id: 'enemy-mage',
        reactor_character_id: 'wizard-2',
        options: [{ type: 'counterspell' }],
      },
    }, 'char-1')

    expect(prompt).toEqual({
      trigger: 'spell_cast',
      caster_id: 'enemy-mage',
      reactor_character_id: 'wizard-2',
      target_id: 'enemy-mage',
      options: [{ type: 'counterspell', target_id: 'enemy-mage' }],
    })
  })

  it('restores pending spell reaction targets from the caster id after refresh', () => {
    const prompt = getPendingReactionPrompt({
      pending_spell_reaction: {
        trigger: 'spell_cast',
        caster_id: 'enemy-mage',
        reactor_character_id: 'wizard-2',
        options: [{ type: 'counterspell' }],
      },
    }, 'wizard-2')

    expect(prompt.target_id).toBe('enemy-mage')
    expect(prompt.options[0].target_id).toBe('enemy-mage')
  })

  it('restores a pending Bardic spell-save prompt even when reaction was already used', () => {
    const prompt = getPendingReactionPrompt({
      reaction_used: true,
      pending_bardic_spell_save_reaction: {
        trigger: 'spell_save',
        reaction_type: 'bardic_spell_save',
        pending_spell_id: 'spell-1',
        target_id: 'char-1',
        die: 'd8',
        options: [{ type: 'bardic_spell_save', die: 'd8' }],
      },
    }, 'char-1')

    expect(prompt).toEqual({
      trigger: 'spell_save',
      reaction_type: 'bardic_spell_save',
      pending_spell_id: 'spell-1',
      target_id: 'char-1',
      die: 'd8',
      options: [{ type: 'bardic_spell_save', die: 'd8' }],
      reactor_character_id: 'char-1',
    })
  })

  it('does not restore a prompt after the reaction was already used', () => {
    const prompt = getPendingReactionPrompt({
      reaction_used: true,
      pending_attack_reaction: {
        trigger: 'incoming_attack',
        available_reactions: [{ type: 'shield' }],
      },
    }, 'char-1')

    expect(prompt).toBeNull()
  })

  it('restores pending attack reaction targets from the attacker id after refresh', () => {
    const prompt = getPendingReactionPrompt({
      pending_attack_reaction: {
        trigger: 'incoming_attack',
        attacker_id: 'enemy-1',
        reactor_character_id: 'char-1',
        options: [{ type: 'shield' }],
      },
    }, 'char-1')

    expect(prompt.target_id).toBe('enemy-1')
    expect(prompt.options[0].target_id).toBe('enemy-1')
  })

  it('normalizes explicit top-level spell reaction prompts from the caster id', () => {
    const prompt = resolveCombatReactionPrompt({
      playerId: 'wizard-2',
      playerCanReact: true,
      reactionPrompt: {
        trigger: 'spell_cast',
        caster_id: 'enemy-mage',
        options: [{ type: 'counterspell' }],
      },
    })

    expect(prompt).toEqual({
      trigger: 'spell_cast',
      caster_id: 'enemy-mage',
      reactor_character_id: 'wizard-2',
      target_id: 'enemy-mage',
      options: [{ type: 'counterspell', target_id: 'enemy-mage' }],
    })
  })

  it('prioritizes a controlled movement beneficiary before another character pending smite', () => {
    const pending = { trigger: 'maneuver_movement', reactor_character_id: 'ally', pending_reaction_id: 'movement' }
    const setters = createSetters({ setSmitePrompt: vi.fn() })
    const combatData = { reaction_pending: true, turn_order: [{ character_id: 'hero' }], turn_states: {
      hero: { pending_smite: { target_id: 'enemy', used: false } }, ally: { pending_maneuver_move: pending },
    } }
    const sessionData = { player: { id: 'hero' }, companions: [{ id: 'ally' }], controlled_character_ids: ['hero', 'ally'] }
    expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('ally')
    expect(setters.setSmitePrompt).toHaveBeenLastCalledWith(null)
    expect(setters.setReactionPrompt).toHaveBeenLastCalledWith(pending)
    combatData.turn_states.ally = {}
    combatData.reaction_pending = false
    expect(applyCombatSessionSnapshot({ combatData, sessionData, ...setters }).playerId).toBe('hero')
    expect(setters.setSmitePrompt).toHaveBeenLastCalledWith(expect.objectContaining({ show: true }))
  })

  it('hides the attacker smite dialog while another owner is moving', () => {
    const setters = createSetters({ setSmitePrompt: vi.fn() })
    applyCombatSessionSnapshot({ combatData: { reaction_pending: true, turn_states: {
      hero: { pending_smite: { target_id: 'enemy', used: false } }, ally: {},
    } }, sessionData: { player: { id: 'hero' }, controlled_character_ids: ['hero'] }, ...setters })
    expect(setters.setSmitePrompt).toHaveBeenLastCalledWith(null)
  })
})
