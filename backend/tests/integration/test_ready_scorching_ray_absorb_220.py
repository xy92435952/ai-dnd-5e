"""A real focused Ready ray can continue its paid dice after an enemy defense."""

from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_scorching_ray_enemy_shield_counter_receipts_196 import (
    CHOSEN_D20, DAMAGE_DICE, prepare_ray_battle,
)
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_first_paid_ready_ray_absorption_uses_the_existing_movement_parent(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, holder, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    await prepare_ray_battle(db_session, shield_battle, adjacent=False, can_counter=True, shield_slots=2)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    configure, rolls = recorded_dice
    configure(d20=CHOSEN_D20, damage=[die for ray in DAMAGE_DICE for die in ray])

    ready = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2})
    declared = await request(client, 'absorb-ready-ray-declare', url+'/ready-action', headers, ready)
    assert declared['turn_state']['action_used'] and not rolls
    for index in (1, 2):
        ended = await request(client, f'absorb-ready-ray-turn-{index}', url+'/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'absorb-ready-ray-dash', url+'/ai-turn', headers, ai)
    assert opening['pending_movement'] and opening['reaction_prompt']['trigger'] == 'readied_spell'
    release = ready_choice(holder, combat, opening['reaction_prompt'], 'ready_spell')
    stage = await request(client, 'absorb-ready-ray-release', url+'/reaction', headers, release)
    frozen = await saved(db_session, session, combat, holder, observer)
    capture('absorb-ready-ray-checkpoint', {'dice': rolls, 'HP': frozen['enemy']['hp_current'],
        'position': frozen['positions']['target'], 'slots': frozen['enemy']['spell_slots']})
    assert stage.get('pending_counterspell') and stage['pending_movement'] and stage['pending_defense']
    assert frozen['enemy']['hp_current'] == 100 and frozen['enemy']['spell_slots'] == {'1st': 1}
    assert rolls == [(20, 10), (6, 2), (6, 3)]
    frame = frozen['turns'][holder.id][FRAME]
    pending = frame['context']['pending']
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert window.cast_state['parent_frame'] == frame
    assert window.cast_state['damage_key'] == 'ray_damage' and window.cast_state['ray_index'] == 1
    assert pending['attack_roll']['d20'] == 10 and pending['ray_sequence']['index'] == 0
    assert pending['ray_damage']['raw_damage'] == 5 and not pending['ray_sequence']['results']
    board = await request(client, 'absorb-ready-ray-board', url, headers)
    prompt = board['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == 'target' and prompt['spell_level'] == 1
    decision = counter_choice(observer, combat, prompt, 'decline')
    finished = await request(client, 'absorb-ready-ray-decline-counter', url+'/reaction', headers, decision)
    assert not finished.get('pending_counterspell') and not finished.get('pending_movement')
    assert await request(client, 'absorb-ready-ray-decline-replay', url+'/reaction', headers, decision) == finished
    terminal = await request(client, 'absorb-ready-ray-terminal-dash', url+'/ai-turn', headers, ai)
    assert await request(client, 'absorb-ready-ray-terminal-dash-replay', url+'/ai-turn', headers, ai) == terminal
    result, = terminal['ready_action_results']
    beams = result['dice_detail']['rays']
    assert [beam['attack_roll']['d20'] for beam in beams] == CHOSEN_D20
    assert [beam['raw_damage'] for beam in beams] == [5, 9, 7]
    assert [beam['damage'] for beam in beams] == [2, 4, 3]
    effect = result['reaction_effect']
    assert effect['type'] == 'absorb_elements' and effect['ray_index'] == 1
    assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (5, 2, 3)
    settled = await saved(db_session, session, combat, holder, observer)
    assert settled['enemy']['hp_current'] == 91 and settled['enemy']['spell_slots'] == {'1st': 1}
    assert settled['positions']['target'] == {'x': 6, 'y': 5}
    assert settled['attacker_slots'] == {'2nd': 1} and settled['ally_slots'] == {'3rd': 1}
    assert rolls == [(20, 10), (6, 2), (6, 3), (20, 14), (6, 4), (6, 5), (20, 9), (6, 1), (6, 6)]
    assert planner.await_count == 1
