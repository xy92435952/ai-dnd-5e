import { describe, expect, it, vi } from 'vitest'
const { post, responseUse } = vi.hoisted(() => ({ post: vi.fn().mockResolvedValue({}), responseUse: vi.fn() }))
vi.mock('axios', () => ({ default: { create: () => ({ post,
  interceptors: { request: { use: vi.fn() }, response: { use: responseUse } },
}) } }))
import { gameApi } from '../client'

it.each([
  ['current token', 'same-token', false],
  ['late old token', 'old-token', true],
  ['unauthed request', null, true],
])('only retires the current account’s reaction journal on its own 401 (%s)', async (_, requestToken, keep) => {
  const location = window.location.pathname + window.location.search + window.location.hash
  window.history.replaceState(null, '', '/login')
  localStorage.setItem('token', 'same-token')
  localStorage.setItem('user', JSON.stringify({ user_id: 'account' }))
  const key = 'combat-reaction:account:session:battle'
  sessionStorage.setItem(key, 'saved')
  sessionStorage.setItem('unrelated', 'retained')
  const reject = responseUse.mock.calls[0][1]
  try {
    await expect(reject({ response: { status: 401 }, config: {
      headers: { get: () => requestToken ? `Bearer ${requestToken}` : undefined },
    } })).rejects.toMatchObject({ status: 401 })
    expect(localStorage.getItem('token')).toBe(keep ? 'same-token' : null)
    expect(Boolean(localStorage.getItem('user'))).toBe(keep)
    expect(sessionStorage.getItem(key)).toBe(keep ? 'saved' : null)
    expect(sessionStorage.getItem('unrelated')).toBe('retained')
  } finally {
    window.history.replaceState(null, '', location)
  }
})


it('preserves an optional condition command identity on add and remove', async () => {
  const intent = { request_id: 'condition-1', combat_id: 'battle' }
  await gameApi.addCondition('s', 'caster', 'stunned', true, 3, intent)
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/condition/add', {
    ...intent, entity_id: 'caster', condition: 'stunned', is_enemy: true, rounds: 3,
  })
  await gameApi.removeCondition('s', 'caster', 'stunned', true, intent)
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/condition/remove', {
    ...intent, entity_id: 'caster', condition: 'stunned', is_enemy: true,
  })
  await gameApi.addCondition('s', 'caster', 'prone')
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('request_id')
})

it('binds explicit Feather Fall targets to the original combat reaction', async () => {
  const intent = { pendingReactionId: 'fall', combatId: 'battle' }
  await gameApi.useReaction('s', 'feather_fall', 'anchor', 'caster', {
    ...intent, featherFallTargetIds: ['second'],
  })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
    reaction_type: 'feather_fall', target_id: 'anchor', character_id: 'caster',
    pending_reaction_id: 'fall', combat_id: 'battle', feather_fall_target_ids: ['second'],
  })
  await gameApi.useReaction('s', 'feather_fall', 'anchor', 'caster', intent)
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('feather_fall_target_ids')
  await gameApi.useReaction('s', 'feather_fall', 'anchor', 'caster', {
    ...intent, featherFallTargetIds: ['second'], metamagic: 'subtle', spellSlotLevel: 4,
  })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
    reaction_type: 'feather_fall', target_id: 'anchor', character_id: 'caster', pending_reaction_id: 'fall',
    combat_id: 'battle', feather_fall_target_ids: ['second'], metamagic: 'subtle', spell_slot_level: 4,
  })
})

it('keeps a chosen Feather Fall exploration slot separate from feat or decline', async () => {
  const identity = { character_id: 'caster', prompt_id: 'fall' }
  await gameApi.useExplorationReaction('s', 'feather_fall', 'caster', 'fall', { spellSlotLevel: 4, targetIds: ['ally'] })
  expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', {
    ...identity, reaction_type: 'feather_fall', spell_slot_level: 4, target_ids: ['ally'],
  })
  await gameApi.useExplorationReaction('s', 'decline', 'caster', 'fall', { spellSlotLevel: 4 })
  expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', { ...identity, reaction_type: 'decline' })
})

it('sends release target ids only for the explicit prepared-spell selection', async () => {
  await gameApi.useReaction('s', 'ready_spell', 'mover', 'caster', {
    pendingReactionId: 'release', combatId: 'battle', readySpellTargetIds: ['mover', 'other'] })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
    ready_spell_target_ids: ['mover', 'other'], pending_reaction_id: 'release' }))
  await gameApi.useReaction('s', 'decline', 'mover', 'caster', { pendingReactionId: 'release', combatId: 'battle' })
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('ready_spell_target_ids')
})

it('serializes explicit Magic Initiate Feather Fall source only on its original combat or exploration request', async () => {
  const feat = { featherFallSource: 'magic_initiate', metamagic: 'subtle', spellSlotLevel: 1 }
  await gameApi.useReaction('s', 'feather_fall', 'anchor', 'caster', {
    pendingReactionId: 'fall', combatId: 'battle', featherFallTargetIds: ['ally'], ...feat,
  })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
    reaction_type: 'feather_fall', target_id: 'anchor', character_id: 'caster', pending_reaction_id: 'fall',
    combat_id: 'battle', feather_fall_target_ids: ['ally'], feather_fall_source: 'magic_initiate', metamagic: 'subtle',
  })
  await gameApi.useExplorationReaction('s', 'feather_fall', 'caster', 'fall', { targetIds: ['ally'], ...feat })
  expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', {
    reaction_type: 'feather_fall', character_id: 'caster', prompt_id: 'fall', target_ids: ['ally'],
    feather_fall_source: 'magic_initiate', metamagic: 'subtle',
  })
  await gameApi.useReaction('s', 'decline', 'anchor', 'caster', { pendingReactionId: 'fall', combatId: 'battle', ...feat })
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('feather_fall_source')
  await gameApi.useExplorationReaction('s', 'decline', 'caster', 'fall', feat)
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('feather_fall_source')
})

it.each([['artificer_initiate', {}], ['artificer_initiate_slot', { spell_slot_level: 4 }]])(
  'preserves the %s Feather Fall payment on both reaction endpoints', async (source, expected) => {
    const payment = { featherFallSource: source, spellSlotLevel: 4 }
    await gameApi.useReaction('s', 'feather_fall', 'target', 'caster', {
      pendingReactionId: 'fall', combatId: 'battle', ...payment,
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
      reaction_type: 'feather_fall', target_id: 'target', character_id: 'caster', pending_reaction_id: 'fall',
      combat_id: 'battle', feather_fall_source: source, ...expected,
    })
    await gameApi.useExplorationReaction('s', 'feather_fall', 'caster', 'fall', payment)
    expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', {
      reaction_type: 'feather_fall', character_id: 'caster', prompt_id: 'fall', feather_fall_source: source, ...expected,
    })
  },
)

it('keeps exploration Shield feat and slot payments exclusive on the original prompt', async () => {
  const endpoint = '/game/sessions/s/exploration-reaction'
  const identity = { character_id: 'hero', prompt_id: 'dart-shield' }
  const send = (kind, options) => gameApi.useExplorationReaction('s', kind, 'hero', 'dart-shield', options)
  const magicInitiate = { shieldSource: 'magic_initiate', spellSlotLevel: 1 }
  for (const [options, payment] of [
    [magicInitiate, { shield_source: 'magic_initiate' }],
    [{ ...magicInitiate, metamagic: 'subtle' }, { shield_source: 'magic_initiate', metamagic: 'subtle' }],
    [{ spellSlotLevel: 1 }, { spell_slot_level: 1 }],
    [{ spellSlotLevel: 1, metamagic: 'subtle' }, { spell_slot_level: 1, metamagic: 'subtle' }],
  ]) {
    await send('shield', options)
    expect(post).toHaveBeenLastCalledWith(endpoint, { ...identity, reaction_type: 'shield', ...payment })
  }
  await send('decline', { ...magicInitiate, metamagic: 'subtle' })
  expect(post).toHaveBeenLastCalledWith(endpoint, { ...identity, reaction_type: 'decline' })
})

it('serializes Absorb Elements with the exact feat source and only paid slot ranks', async () => {
  const combat = (type, options) => gameApi.useReaction('s', type, 'fire', 'hero',
    { pendingReactionId: 'trap', combatId: 'battle', ...options })
  const exploration = (type, options) => gameApi.useExplorationReaction('s', type, 'hero', 'trap', options)
  const feat = { absorbElementsSource: 'magic_initiate', spellSlotLevel: 1 }
  for (const [send, endpoint, identity] of [
    [combat, '/game/combat/s/reaction', { target_id: 'fire', combat_id: 'battle', pending_reaction_id: 'trap' }],
    [exploration, '/game/sessions/s/exploration-reaction', { prompt_id: 'trap' }],
  ]) {
    const body = { ...identity, reaction_type: 'absorb_elements', character_id: 'hero' }
    for (const [options, payment] of [
      [feat, { absorb_elements_source: 'magic_initiate' }],
      [{ absorbElementsSource: 'artificer_initiate', spellSlotLevel: 1 }, { absorb_elements_source: 'artificer_initiate' }],
      [{ absorbElementsSource: 'artificer_initiate_slot', spellSlotLevel: 3 },
        { absorb_elements_source: 'artificer_initiate_slot', spell_slot_level: 3 }],
      [{ ...feat, metamagic: 'subtle' }, { absorb_elements_source: 'magic_initiate', metamagic: 'subtle' }],
      [{ spellSlotLevel: 1 }, { spell_slot_level: 1 }],
      [{ spellSlotLevel: 1, metamagic: 'subtle' }, { spell_slot_level: 1, metamagic: 'subtle' }],
    ]) {
      await send('absorb_elements', options)
      expect(post).toHaveBeenLastCalledWith(endpoint, { ...body, ...payment })
    }
    await send('decline', { absorbElementsSource: 'magic_initiate', metamagic: 'subtle' })
    expect(post).toHaveBeenLastCalledWith(endpoint, { ...body, reaction_type: 'decline' })
  }
})

it('sends the chosen element only on the owning combat Absorb Elements request', async () => {
  const trigger = { pendingReactionId: 'mixed-hit', combatId: 'battle', absorbElementsDamageType: 'acid' }
  const body = { pending_reaction_id: 'mixed-hit', combat_id: 'battle', target_id: 'enemy', character_id: 'hero' }
  await gameApi.useReaction('s', 'absorb_elements', 'enemy', 'hero', { ...trigger, spellSlotLevel: 3 })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
    ...body, reaction_type: 'absorb_elements', spell_slot_level: 3, absorb_elements_damage_type: 'acid',
  })
  await gameApi.useReaction('s', 'decline', 'enemy', 'hero', trigger)
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', { ...body, reaction_type: 'decline' })
})

it('serializes only explicit reaction spell metamagic on the existing combat and exploration routes', async () => {
  const combat = (type, options = {}) => gameApi.useReaction('s', type, 'mage', 'sorcerer',
    { pendingReactionId: 'counter', combatId: 'battle', ...options })
  const exploration = (type, options = {}) => gameApi.useExplorationReaction('s', type, 'sorcerer', 'world-counter', options)
  for (const [send, endpoint, identifiers, spells] of [
    [combat, '/game/combat/s/reaction', { pending_reaction_id: 'counter', combat_id: 'battle', target_id: 'mage' },
      ['counterspell', 'shield', 'absorb_elements', 'hellish_rebuke']],
    [exploration, '/game/sessions/s/exploration-reaction', { prompt_id: 'world-counter' }, ['counterspell', 'absorb_elements']],
  ]) {
    for (const reactionType of spells) {
      await send(reactionType, { spellSlotLevel: 3, metamagic: 'subtle' })
      const body = { character_id: 'sorcerer', reaction_type: reactionType, spell_slot_level: 3, ...identifiers }
      expect(post).toHaveBeenLastCalledWith(endpoint, { ...body, metamagic: 'subtle' })
      await send(reactionType, { spellSlotLevel: 3 })
      expect(post).toHaveBeenLastCalledWith(endpoint, body)
    }
    for (const reactionType of ['decline', 'bardic_counterspell_check', 'cutting_words_counterspell_check']) {
      await send(reactionType, { metamagic: 'subtle' })
      expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('metamagic')
    }
  }
})

it.each([
  ['planned', ['first', 'second', 'first']],
  ['sequential', ['first']],
  [undefined, ['first']],
])('posts an active Scorching Ray proposal with targeting %s', async (mode, targetIds) => {
  const body = { request_id: 'ray-1', combat_id: 'battle', expected_turn_token: '1:0:wizard',
    caster_id: 'wizard', spell_name: '灼热射线', spell_level: 2, target_id: 'first', target_ids: targetIds }
  const targeting = mode ? { ray_targeting: mode } : {}
  await gameApi.spellRoll('s', { ...body, ...targeting })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/spell-roll', { ...body, ...targeting })
})

describe('reaction API payload', () => {
  it('sends only the chosen members of the original falling group', async () => {
    await gameApi.useExplorationReaction('s', 'feather_fall', 'wizard', 'falling-group', { targetIds: ['ally', 'scout'] })
    expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', {
      reaction_type: 'feather_fall', character_id: 'wizard', prompt_id: 'falling-group', target_ids: ['ally', 'scout'],
    })
    await gameApi.useExplorationReaction('s', 'feather_fall', 'wizard', 'falling-group', {
      targetIds: ['ally', 'scout'], metamagic: 'subtle', spellSlotLevel: 1,
    })
    expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', {
      reaction_type: 'feather_fall', character_id: 'wizard', prompt_id: 'falling-group',
      target_ids: ['ally', 'scout'], metamagic: 'subtle', spell_slot_level: 1,
    })
  })

  it.each(['absorb_elements', 'counterspell'])('binds the selected exploration %s slot to the original prompt', async reactionType => {
    await gameApi.useExplorationReaction('s', reactionType, 'wizard', 'return-absorb', { spellSlotLevel: 3 })
    expect(post).toHaveBeenLastCalledWith('/game/sessions/s/exploration-reaction', {
      reaction_type: reactionType, character_id: 'wizard', prompt_id: 'return-absorb', spell_slot_level: 3,
    })
  })

  it('sends the bound Orb element and Subtle choice for Ready while preserving old omitted fields', async () => {
    await gameApi.readyAction('s', 'caster', 'foe', { actionType: 'spell', spellName: '繁彩球',
      spellLevel: 1, spellDamageType: 'lightning', metamagic: 'subtle', requestId: 'orb-ready',
      combatId: 'battle', expectedTurnToken: '1:0:caster' })
    expect(post.mock.calls.at(-1)[1]).toMatchObject({ spell_name: '繁彩球', spell_damage_type: 'lightning',
      metamagic: 'subtle', request_id: 'orb-ready', combat_id: 'battle', expected_turn_token: '1:0:caster' })
    await gameApi.readyAction('s', 'caster', 'foe', { actionType: 'spell', spellName: '火焰射线', spellLevel: 0 })
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('spell_damage_type')
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('metamagic')
  })
  it('marks only the explicit automatic command while preserving its event identity', async () => {
    await gameApi.useReaction('s', 'riposte', 'enemy', 'ally', {
      pendingReactionId: 'event', combatId: 'battle', automaticReaction: true })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
      reaction_type: 'riposte', target_id: 'enemy', character_id: 'ally',
      pending_reaction_id: 'event', combat_id: 'battle', automatic_reaction: true })
    await gameApi.useReaction('s', 'riposte', 'enemy', 'ally', { pendingReactionId: 'event', combatId: 'battle' })
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('automatic_reaction')
  })
  it.each(['none', 'precision'])('binds the %s launch choice to the reaction event', async attackManeuver => {
    await gameApi.useReaction('s', 'opportunity_attack', 'foe', 'fighter', {
      pendingReactionId: 'event', combatId: 'battle', attackManeuver,
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
      reaction_type: 'opportunity_attack', target_id: 'foe', character_id: 'fighter',
      pending_reaction_id: 'event', combat_id: 'battle', attack_maneuver: attackManeuver,
    })
  })
  it('keeps the Ready attack intent bound to a stable request', async () => {
    await gameApi.readyAction('s', 'fighter', 'foe', { combatId: 'battle', expectedTurnToken: '1:0:fighter',
      requestId: 'ready-1', isRanged: true, attackManeuver: 'precision' })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/ready-action', {
      entity_id: 'fighter', target_id: 'foe', action_type: 'attack', trigger: 'target_moves',
      combat_id: 'battle', expected_turn_token: '1:0:fighter', request_id: 'ready-1', is_ranged: true,
      attack_maneuver: 'precision',
    })
  })
  it('maps a bound prepared move without spending its optional maneuver immediately', async () => {
    await gameApi.readyAction('s', 'fighter', 'trigger', { actionType: 'move', moveToX: 4, moveToY: 5,
      combatId: 'battle', expectedTurnToken: '1:0:fighter', evasiveFootwork: true })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/ready-action', {
      entity_id: 'fighter', target_id: 'trigger', action_type: 'move', trigger: 'target_moves',
      move_to_x: 4, move_to_y: 5, combat_id: 'battle', expected_turn_token: '1:0:fighter', evasive_footwork: true,
    })
  })
  it('keeps evasive footwork optional and bound to reaction movement', async () => {
    const intent = { pendingReactionId: 'move', combatId: 'battle', maneuverMovePath: [{ x: 4, y: 5 }] }
    await gameApi.useReaction('s', 'maneuver_move', null, 'hero', { ...intent, evasiveFootwork: true })
    expect(post.mock.calls.at(-1)[1]).toMatchObject({ evasive_footwork: true, pending_reaction_id: 'move', combat_id: 'battle' })
    await gameApi.useReaction('s', 'maneuver_move', null, 'hero', intent)
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('evasive_footwork')
  })
  it('binds disarm to the original offered object', async () => {
    await gameApi.useReaction('s', 'disarm_attack', 'target', 'hero', {
      pendingReactionId: 'hit', combatId: 'battle', maneuverItemKey: 'weapon:1:digest',
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
      reaction_type: 'disarm_attack', maneuver_item_key: 'weapon:1:digest',
    }))
  })
  it.each([0, 5, 10, 15])('sends an explicit pushing distance of %i feet', async distance => {
    await gameApi.useReaction('s', 'pushing_attack', 'target', 'hero', {
      pendingReactionId: 'push', combatId: 'battle', maneuverDistanceFt: distance,
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
      reaction_type: 'pushing_attack', maneuver_distance_ft: distance,
    }))
  })
  it('keeps a maneuver bound to its request, actor and original turn', async () => {
    const intent = { request_id: 'intent', combat_id: 'battle', character_id: 'fighter', expected_turn_token: '1:0:fighter' }
    await gameApi.maneuver('s', 'rally', 'ally', intent)
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/maneuver', { ...intent, maneuver_name: 'rally', target_id: 'ally' })
  })
  it('sends only the chosen original die identity and keeps old choices unchanged', async () => {
    await gameApi.useReaction('s', 'indomitable', null, 'hero', {
      pendingReactionId: 'save', combatId: 'battle', indomitableDie: 'other',
    })
    expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', expect.objectContaining({
      reaction_type: 'indomitable', indomitable_die: 'other', pending_reaction_id: 'save', combat_id: 'battle',
    }))
    await gameApi.useReaction('s', 'indomitable', null, 'hero', { pendingReactionId: 'save', combatId: 'battle' })
    expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('indomitable_die')
  })
})


it.each(['shield', 'absorb_elements'])('sends the selected %s slot and omits a legacy choice', async reactionType => {
  await gameApi.useReaction('s', reactionType, 'enemy', 'hero', {
    pendingReactionId: 'event', combatId: 'battle', spellSlotLevel: 4,
  })
  expect(post.mock.calls.at(-1)[1]).toMatchObject({ reaction_type: reactionType, spell_slot_level: 4 })
  await gameApi.useReaction('s', reactionType, 'enemy', 'hero', { pendingReactionId: 'event', combatId: 'battle' })
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('spell_slot_level')
})

it('sends explicit Infernal Legacy with the optional Subtle mode and preserves the fixed second level', async () => {
  await gameApi.useReaction('s', 'hellish_rebuke', 'enemy', 'hero', {
    pendingReactionId: 'event', combatId: 'battle', spellSlotLevel: 2, rebukeSource: 'infernal_legacy',
  })
  expect(post.mock.calls.at(-1)[1]).toMatchObject({ rebuke_source: 'infernal_legacy', spell_slot_level: 2 })
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('metamagic')
  await gameApi.useReaction('s', 'hellish_rebuke', 'enemy', 'hero', {
    pendingReactionId: 'event', combatId: 'battle', spellSlotLevel: 2, rebukeSource: 'infernal_legacy', metamagic: 'subtle',
  })
  expect(post).toHaveBeenLastCalledWith('/game/combat/s/reaction', {
    reaction_type: 'hellish_rebuke', target_id: 'enemy', character_id: 'hero', pending_reaction_id: 'event',
    combat_id: 'battle', spell_slot_level: 2, rebuke_source: 'infernal_legacy', metamagic: 'subtle',
  })
  await gameApi.useReaction('s', 'hellish_rebuke', 'enemy', 'hero', { pendingReactionId: 'event', combatId: 'battle' })
  expect(post.mock.calls.at(-1)[1]).not.toHaveProperty('rebuke_source')
})

it('keeps Magic Initiate Shield feat-only with an optional Subtle choice and an independent slot payload', async () => {
  const trigger = { pendingReactionId: 'shield-window', combatId: 'battle' }
  await gameApi.useReaction('s', 'shield', 'enemy', 'hero', { ...trigger, shieldSource: 'magic_initiate' })
  const body = { reaction_type: 'shield', target_id: 'enemy', character_id: 'hero',
    pending_reaction_id: 'shield-window', combat_id: 'battle' }
  expect(post.mock.calls.at(-1)[1]).toEqual({ ...body, shield_source: 'magic_initiate' })
  await gameApi.useReaction('s', 'shield', 'enemy', 'hero', { ...trigger, shieldSource: 'magic_initiate', metamagic: 'subtle' })
  expect(post.mock.calls.at(-1)[1]).toEqual({ ...body, shield_source: 'magic_initiate', metamagic: 'subtle' })
  await gameApi.useReaction('s', 'shield', 'enemy', 'hero', { ...trigger, spellSlotLevel: 1 })
  expect(post.mock.calls.at(-1)[1]).toEqual({ ...body, spell_slot_level: 1 })
})
