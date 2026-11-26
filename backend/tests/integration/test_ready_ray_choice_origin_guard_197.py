"""Validate the saved movement before rolling the next real Ready ray."""
import pytest

from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request, saved
from tests.integration.test_ready_scorching_ray_enemy_shield_counter_receipts_196 import prepare_ray_battle
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_ready_ray_rejects_stale_move_or_ai_before_next_attack_roll(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
        'dash', ready=False)
    await prepare_ray_battle(db_session, shield_battle, adjacent=False, can_counter=True, shield_slots=1)
    rng, rolls = recorded_dice
    rng(d20=[14, 10], damage=[2, 3, 4, 5])
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': 'sequential'})
    await request(client, 'b197-declare', url + '/ready-action', headers, declaration)
    for turn in (1, 2):
        ended = await request(client, f'b197-end-{turn}', url + '/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opened = await request(client, 'b197-original-ai', url + '/ai-turn', headers, ai)
    release = ready_choice(caster, combat, opened['reaction_prompt'], 'ready_spell')
    first = await request(client, 'b197-release-first', url + '/reaction', headers, release)
    choice = pick_ray(caster, combat, first['reaction_prompt'], 'ray_target', 'target')
    assert rolls == [(20, 14), (6, 2), (6, 3)]
    await db_session.refresh(combat)
    movement_request_id = movement_frame(combat, 'target', 0)['request']['request_id']
    keys = (f'move:{movement_request_id}', f"ai-enemy-ready-spell-origin:{combat.id}:{ai['expected_turn_token']}")
    for number, key in enumerate(keys):
        await db_session.refresh(session)
        original = combat_receipt(session, key).fingerprint
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[key].fingerprint = '0' * 64
        write_gameplay_state(session, state)
        await db_session.commit()
        snapshot = await saved(db_session, session, combat, caster, observer)
        await request(client, f'b197-stale-origin-{number}', url + '/reaction', headers, choice, status=409)
        assert await saved(db_session, session, combat, caster, observer) == snapshot
        assert rolls == [(20, 14), (6, 2), (6, 3)]
        assert combat_receipt(session, f"reaction:{choice['pending_reaction_id']}") is None
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[key].fingerprint = original
        write_gameplay_state(session, state)
        await db_session.commit()
    second = await request(client, 'b197-recovered-second', url + '/reaction', headers, choice)
    assert second['pending_counterspell'] and second['pending_movement']
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    shield_decline = counter_choice(observer, combat, second['reaction_prompt'], 'decline')
    third = await request(client, 'b197-decline-counter', url + '/reaction', headers, shield_decline)
    assert third['pending_movement'] and not third['pending_counterspell']
    third_decline = pick_ray(caster, combat, third['reaction_prompt'], 'decline')
    finished = await request(client, 'b197-stop-third', url + '/reaction', headers, third_decline)
    assert not finished['pending_movement']
    terminal = await request(client, 'b197-original-ai-resumes', url + '/ai-turn', headers, ai)
    assert terminal['entity_positions']['target'] == {'x': 6, 'y': 5}
    assert planner.await_count == 1 and rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
