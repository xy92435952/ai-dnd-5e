import { beforeEach, describe, expect, it, vi } from 'vitest'
const { play } = vi.hoisted(() => ({ play: vi.fn() }))
vi.mock('./gameAudio', () => ({ gameAudio: { play } }))
import { combatCue, playCombatResult } from './combatAudio'

describe('confirmed combat sounds', () => {
  beforeEach(() => play.mockClear())
  it.each([
    [{ action: 'attack_damage_pending', is_crit: true, reaction_prompt: null }, null],
    [{ pending_damage: true, total_damage: 9, is_crit: true }, null],
    [{ action: 'attack_roll', attack_result: { hit: true } }, null],
    [{ action: 'attack_roll', attack_result: { hit: false } }, 'miss'],
    [{ total_damage: 7, is_crit: true }, 'crit'],
    [{ damage: 7 }, 'hit'],
    [{ heal: 8 }, 'heal'],
    [{ action: 'spell' }, 'spell'],
    [{ action: 'reaction_prompt', damage: 8 }, null],
    [{ damage: 8, reaction_prompt: { resolution_stage: 'before_damage' } }, null],
    [{ attack_result: { hit: true }, dice_result: { awaiting_reaction: true } }, null],
    [{ combat: { round_number: 2, enemies: [{ hp_current: 4 }] } }, null],
  ])('uses explicit result fields %j', (result, expected) => expect(combatCue(result)).toBe(expected))
  it('does not announce a recovered receipt, even when it has a successful hit', () => {
    playCombatResult('session', { damage: 12 }, { recovery: true })
    expect(play).not.toHaveBeenCalled()
  })
  it('uses the same per-session revision key for confirmed results', () => {
    playCombatResult('session', { damage: 12, combat_revision: 42 })
    expect(play).toHaveBeenCalledWith('hit', { eventId: 'session:combat:42' })
  })
})
