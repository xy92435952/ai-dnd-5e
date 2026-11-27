"""Exercise a paid Ready Thunderwave whose push deals a separate fire injury."""
from copy import deepcopy
from dataclasses import dataclass
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import MoveRequest
from models import Character, CombatState, Session
from services import ai_combat_agent
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_mending_targets import companion
from tests.integration.test_pushing_indomitable_hazards import HAZARD
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


ROLLS = [(20, 1), (8, 4), (8, 4), (6, 5), (20, 1)]
TRIGGER_CELL = {'x': 7, 'y': 5}
FIRE_CELL = {'x': 9, 'y': 5}


@dataclass
class ReadyWave:
    session: Session
    combat: CombatState
    caster: Character
    observer: Character
    target: str
    mover: str
    host: dict
    guest: dict
    draws: list
    planner: AsyncMock
    declaration: dict
    declared: dict
    ai: dict
    move: dict
    release: dict
    stage: dict

    @property
    def url(self):
        return f'/game/combat/{self.session.id}'


async def ready_wave_setup(client, db, authentic_absorber, combat_turn_intent, monkeypatch, *, mode='automatic', trigger_rule='enters_reach', human=False):
    session, combat, caster, observer, target, host, guest, set_dice, draws = authentic_absorber
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 2}
    if mode not in {'decline', 'counter'}:
        observer.known_spells = observer.prepared_spells = []
        observer.spell_slots = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(resistances=['thunder'], spell_slots={'1st': int(mode != 'exhausted')})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 6, 'y': 5},
        observer.id: {'x': 19, 'y': 5}, target: {'x': 8, 'y': 5}}
    mover = target
    if human:
        ally = await companion(db, session, caster)
        ally.user_id = caster.user_id
        set_character_control(session, ally, user_id=caster.user_id)
        combat.entity_positions = {**combat.entity_positions, target: TRIGGER_CELL, ally.id: {'x': 4, 'y': 7}}
        combat.turn_order = [combat.turn_order[0], {'character_id': ally.id, 'name': ally.name},
            *combat.turn_order[1:]]
        mover = ally.id
        trigger_rule = 'any_movement'
    combat.grid_data = {**combat.grid_data, '9_5': {**HAZARD, 'damage_type': 'fire'}}
    await db.commit()

    planner = AsyncMock(return_value={'action_type': 'dash', 'target_id': caster.id, '_planned': True,
                                     '_destination': {'x': 7, 'y': 5}, 'reason': 'Follow the aisle.'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planner)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    set_dice(d20=[1, 1], damage=[4, 4, 5])
    draws.clear()

    url = f'/game/combat/{session.id}'
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': mover, 'trigger': 'target_moves', 'trigger_match': trigger_rule,
        'spell_name': 'Thunderwave', 'spell_level': 1, 'aoe_direction': '1_0', 'area_face_offset_ft': 0})
    declared = await request(client, 'ready-wave-declaration', url + '/ready-action', host, declaration)
    await db.refresh(caster)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    assert caster.spell_slots == {'1st': 1} and not draws
    ended = await request(client, 'ready-wave-end-turn', url + '/end-turn', host, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    await db.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    if human:
        move_body = await combat_turn_intent(session.id, {'entity_id': mover, 'to_x': 4, 'to_y': 9})
        opened = await request(client, 'ready-wave-human-move', url + '/move', host, move_body)
    else:
        opened = await request(client, 'ready-wave-original-ai', url + '/ai-turn', host, ai)
    prompt = opened['reaction_prompt']
    assert opened['pending_movement'] and prompt['trigger'] == 'readied_spell'
    assert prompt['target_id'] == mover and opened['entity_positions'][target] == TRIGGER_CELL
    assert not draws and planner.await_count == int(not human)
    await db.refresh(combat)
    move = MoveRequest(**movement_frame(combat, mover, 0)['request']).model_dump()
    if mode == 'spent':
        save_turn_state(combat, target, {**get_turn_state(combat, target), 'reaction_used': True})
        await db.commit()
    release = ready_choice(caster, combat, prompt, 'ready_spell')
    stage = await request(client, 'ready-wave-release', url + '/reaction', host, release)
    return ReadyWave(session, combat, caster, observer, target, mover, host, guest, draws, planner,
        declaration, declared, ai, move, release, stage)


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['automatic', 'exhausted', 'spent', 'decline', 'counter'])
async def test_ready_thunderwave_preserves_paid_spell_and_separate_tile_injury(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode):
    battle = await ready_wave_setup(client, db_session, authentic_absorber, combat_turn_intent, monkeypatch, mode=mode)
    session, combat, caster = battle.session, battle.combat, battle.caster
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    enemy, = session.game_state['enemies']
    assert battle.draws == ROLLS and caster.spell_slots == {'1st': 1}
    assert get_turn_state(combat, caster.id)['reaction_used'] and caster.concentration is None

    answer = None
    if mode in {'decline', 'counter'}:
        assert battle.stage.get('pending_counterspell') and battle.stage.get('pending_movement'), (
            mode, enemy['hp_current'], enemy['spell_slots'], battle.draws, battle.stage.get('reaction_prompt'))
        assert battle.stage.get('reaction_prompt') is None
        assert enemy['hp_current'] == 96 and enemy['spell_slots'] == {'1st': 0}
        assert get_turn_state(combat, battle.target)['reaction_used']
        assert combat.entity_positions[battle.target] == FIRE_CELL
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.pending_snapshot['hazard']['rolled_damage'] == 5
        assert window.pending_snapshot['saving_throw']['d20'] == 1
        reloaded = await request(client, 'ready-wave-recover-ai', battle.url + '/ai-turn', battle.host, battle.ai)
        assert reloaded.get('pending_counterspell') and reloaded.get('pending_movement')
        prompt = await guest_prompt(client, 'ready-wave-guest', battle.url, battle.guest, battle.observer, battle.target)
        assert prompt['enemy_hazard_absorb_counterspell'] and prompt['hazard_target_id'] == battle.target
        answer = (counter_choice(battle.observer, combat, prompt, 'counterspell', spell_slot_level=3)
            if mode == 'counter' else counter_choice(battle.observer, combat, prompt, 'decline'))
        await request(client, 'ready-wave-choice', battle.url + '/reaction', battle.guest, answer)
        await db_session.refresh(session)
        await db_session.refresh(combat)
        enemy, = session.game_state['enemies']

    tile_damage = 2 if mode in {'automatic', 'decline'} else 5
    assert (enemy['hp_current'], enemy['spell_slots']) == (
        96 - tile_damage, {'1st': int(mode == 'spent')}), (mode, enemy['hp_current'], enemy['spell_slots'], battle.draws)
    assert get_turn_state(combat, battle.target)['reaction_used'] is (mode != 'exhausted')
    assert combat.entity_positions[battle.target] == FIRE_CELL

    final = await request(client, 'ready-wave-ai-terminal', battle.url + '/ai-turn', battle.host, battle.ai)
    assert not final.get('pending_movement') and not final.get('pending_counterspell')
    resolved, = final['ready_action_results']
    target, = resolved['target_results']
    assert (target['target_id'], target['damage'], target['save']['d20']) == (battle.target, 4, 1)
    assert target['forced_movement']['distance_ft'] == 10
    hazard, = target['forced_movement']['hazards']
    assert (hazard['rolled_damage'], hazard['saving_throw']['d20'], hazard['final_damage']) == (5, 1, tile_damage)
    replay = await request(client, 'ready-wave-release-terminal', battle.url + '/reaction', battle.host, battle.release)
    assert not replay.get('pending_movement') and not replay.get('pending_counterspell')
    if answer:
        assert await request(client, 'ready-wave-ai-replay', battle.url + '/ai-turn', battle.host, battle.ai) == final
        child = await request(client, 'ready-wave-choice-replay', battle.url + '/reaction', battle.guest, answer)
        assert child['reaction_effect']['absorb_elements']['counterspelled'] is (mode == 'counter')
    assert battle.draws == ROLLS and battle.planner.await_count == 1


@pytest.mark.integration
async def test_ready_thunderwave_resumes_a_different_human_mover(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch):
    battle = await ready_wave_setup(client, db_session, authentic_absorber, combat_turn_intent, monkeypatch,
        mode='decline', human=True)
    assert battle.stage['pending_counterspell'] and battle.stage['pending_movement']
    assert battle.stage.get('reaction_prompt') is None
    await db_session.refresh(battle.session)
    await db_session.refresh(battle.combat)
    assert battle.combat.entity_positions[battle.target] == FIRE_CELL
    assert battle.combat.entity_positions[battle.mover] == {'x': 4, 'y': 8}
    enemy, = battle.session.game_state['enemies']
    assert enemy['hp_current'] == 96 and enemy['spell_slots'] == {'1st': 0}
    prompt = await guest_prompt(client, 'ready-wave-human-move-guest', battle.url, battle.guest,
        battle.observer, battle.target)
    answer = counter_choice(battle.observer, battle.combat, prompt, 'decline')
    resolved = await request(client, 'ready-wave-human-move-choice', battle.url + '/reaction', battle.guest, answer)
    assert resolved['target_state']['target_id'] == battle.target and resolved['target_new_hp'] == 94
    final = await request(client, 'ready-wave-human-move-terminal', battle.url + '/move', battle.host, battle.move)
    assert not final.get('pending_movement') and not final.get('pending_counterspell')
    assert final['entity_positions'][battle.mover] == {'x': 4, 'y': 9}
    assert final['entity_positions'][battle.target] == FIRE_CELL
    effect, = final['ready_action_results']
    target, = effect['target_results']
    hazard, = target['forced_movement']['hazards']
    assert target['damage'] == 4 and hazard['final_damage'] == 2
    assert await request(client, 'ready-wave-human-move-replayed', battle.url + '/move', battle.host, battle.move) == final
    await db_session.refresh(battle.session)
    enemy, = battle.session.game_state['enemies']
    assert enemy['hp_current'] == 94 and battle.draws == ROLLS
