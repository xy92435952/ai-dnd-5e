"""Exercise original Thunderwave receipts through a separate Counterspell operator."""
from copy import deepcopy

import pytest
from sqlalchemy import func, select

from models import GameLog
from services.ai_counterspell_service import identity as ai_turn_receipt
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_thunderwave_enemy_tile_241 import open_ai_thunderwave
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_absorb_direct_or_ray_218 import authentic_absorber  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_thunderwave_enemy_tile_241 import ready_wave_setup
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def enemy(session, target_id):
    return next(actor for actor in session.game_state['enemies'] if actor['id'] == target_id)


async def snapshot(db, session, combat, observer):
    await refresh(db, session, combat, observer)
    log_count = await db.scalar(select(func.count(GameLog.id)).where(GameLog.session_id == session.id))
    return deepcopy((session.game_state, session.combat_revision, combat.entity_positions, combat.turn_states,
        combat.current_turn_index, combat.round_number, observer.spell_slots, log_count))


async def assert_window(client, db, *, session, combat, observer, guest, host, url, target_id, contact,
        initial_hp, opening):
    await refresh(db, session, combat, observer)
    assert opening.get('pending_movement') and opening.get('pending_counterspell'), opening
    assert not opening.get('reaction_prompt'), opening
    assert observer.spell_slots == {'3rd': 1}
    assert enemy(session, target_id)['hp_current'] == initial_hp
    assert enemy(session, target_id)['spell_slots'] == {'1st': 0}
    assert get_turn_state(combat, target_id)['reaction_used']
    assert combat.entity_positions[target_id] == contact
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert window.caster_id == target_id and window.cast_state['parent_kind'] == 'enemy_hazard_absorb'
    assert (window.pending_snapshot['hazard']['rolled_damage'], window.pending_snapshot['saving_throw']['d20']) == (5, 1)
    board = await request(client, 'host sees no private terrain choice', url, host)
    assert not (board['turn_states'].get(observer.id) or {}).get('pending_spell_reaction')
    prompt = await guest_prompt(client, 'separate observer owns only terrain Counterspell', url, guest, observer, target_id)
    assert prompt['enemy_hazard_absorb_counterspell'] and prompt['hazard_target_id'] == target_id
    assert prompt['instant_spell_id'] == window.pending_spell_id
    return prompt


async def try_invalid_owner_and_receipt(client, db, *, session, combat, observer, host, guest, url, command,
        original_key, rolls, original_rolls):
    before = await snapshot(db, session, combat, observer)
    await request(client, 'unauthorized observer', url + '/reaction', host, command, status=403)
    await request(client, 'forged terrain target', url + '/reaction', guest,
        {**command, 'target_id': observer.id}, status=409)
    assert await snapshot(db, session, combat, observer) == before
    gameplay = read_gameplay_state(session)
    record = gameplay.adjudication.combat_commands[original_key]
    fingerprint = record.fingerprint
    record.fingerprint = '0' * 64
    write_gameplay_state(session, gameplay)
    await db.commit()
    tampered = await snapshot(db, session, combat, observer)
    await request(client, 'tampered original paid receipt', url + '/reaction', guest, command, status=409)
    assert await snapshot(db, session, combat, observer) == tampered
    assert rolls == original_rolls
    gameplay = read_gameplay_state(session)
    gameplay.adjudication.combat_commands[original_key].fingerprint = fingerprint
    write_gameplay_state(session, gameplay)
    await db.commit()
    assert await snapshot(db, session, combat, observer) == before


async def try_terminal_rollback(client, db, *, session, combat, observer, guest, url, command, original_key,
        target_id, hp, monkeypatch):
    from services import state_revision_service

    before = await snapshot(db, session, combat, observer)

    async def reject_commit(connection, changed_session, **kwargs):
        assert enemy(changed_session, target_id)['hp_current'] == hp
        records = read_gameplay_state(changed_session).adjudication.combat_commands
        assert records[original_key].response
        assert not records[original_key].response.get('pending_movement')
        assert records[f"reaction:{command['pending_reaction_id']}"].response
        raise RuntimeError('Thunderwave hazard receipt rolled back')

    with monkeypatch.context() as fault:
        fault.setattr(state_revision_service, 'commit_revisioned', reject_commit)
        with pytest.raises(RuntimeError, match='Thunderwave hazard receipt rolled back'):
            await client.post(url + '/reaction', headers=guest, json=command)
    assert await snapshot(db, session, combat, observer) == before


async def finish_observer(client, db, *, session, combat, observer, guest, host, url, target_id, contact, end,
        initial_hp, opening, original_key, rolls, original_rolls, monkeypatch):
    prompt = await assert_window(client, db, session=session, combat=combat, observer=observer, guest=guest,
        host=host, url=url, target_id=target_id, contact=contact, initial_hp=initial_hp, opening=opening)
    assert rolls == original_rolls
    command = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    await try_invalid_owner_and_receipt(client, db, session=session, combat=combat, observer=observer,
        host=host, guest=guest, url=url, command=command, original_key=original_key, rolls=rolls,
        original_rolls=original_rolls)
    await try_terminal_rollback(client, db, session=session, combat=combat, observer=observer, guest=guest,
        url=url, command=command, original_key=original_key, target_id=target_id, hp=initial_hp - 5,
        monkeypatch=monkeypatch)
    assert rolls == original_rolls
    result = await request(client, 'finish original terrain reaction', url + '/reaction', guest, command)
    assert not result.get('pending_movement') and not result.get('pending_counterspell'), result
    hazard = result['hazard']
    assert hazard['position'] == contact and hazard['rolled_damage'] == 5
    assert hazard['saving_throw']['ability'] == 'dex' and hazard['saving_throw']['d20'] == 1
    assert hazard['damage'] == 5 and hazard['hp_before'] == initial_hp
    assert result['reaction_effect']['absorb_elements']['counterspelled'] is True
    terminal = await snapshot(db, session, combat, observer)
    assert await request(client, 'exact terrain observer replay', url + '/reaction', guest, command) == result
    assert await snapshot(db, session, combat, observer) == terminal
    assert rolls == original_rolls
    assert observer.spell_slots == {'3rd': 0}
    assert enemy(session, target_id)['hp_current'] == initial_hp - 5
    assert enemy(session, target_id)['spell_slots'] == {'1st': 0}
    assert combat.entity_positions[target_id] == end
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    return terminal


def assert_original_wave(result, target_id, path, spell_damage):
    target = next(item for item in result['target_results'] if item['target_id'] == target_id)
    assert target['damage'] == spell_damage and target['save']['ability'] == 'con' and target['save']['d20'] == 1
    movement = target['forced_movement']
    assert movement['distance_ft'] == 10 and movement['path'] == path
    hazard, = movement['hazards']
    assert hazard['rolled_damage'] == 5 and hazard['saving_throw']['d20'] == 1 and hazard['damage'] == 5


async def test_paid_ai_thunderwave_preserves_terrain_and_counter_receipts(
        client, db_session, shield_battle, recorded_dice, monkeypatch):
    b = await open_ai_thunderwave(client, db_session, shield_battle, recorded_dice, monkeypatch, mode='counter')
    contact, end = {'x': 4, 'y': 5}, {'x': 5, 'y': 5}
    rolls = [(20, 1), (20, 20), (8, 4), (8, 4), (6, 5), (20, 1)]
    assert await request(client, 'exact original AI terrain wait', b.url + '/ai-turn', b.host, b.command) == b.opening
    terminal = await finish_observer(client, db_session, session=b.session, combat=b.combat, observer=b.observer,
        guest=b.guest, host=b.host, url=b.url, target_id=b.target_id, contact=contact, end=end, initial_hp=100,
        opening=b.opening, original_key=ai_turn_receipt(b.combat.id, b.command['expected_turn_token']),
        rolls=b.rolls, original_rolls=rolls, monkeypatch=monkeypatch)
    result = await request(client, 'completed original AI terrain cast', b.url + '/ai-turn', b.host, b.command)
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    assert_original_wave(result, b.target_id, [contact, end], 0)
    assert next(row for row in result['target_results'] if row['target_id'] == b.hero.id)['damage'] == 4
    assert enemy(b.session, b.source_id)['spell_slots'] == {'1st': 1}
    assert await request(client, 'exact completed AI terrain cast', b.url + '/ai-turn', b.host, b.command) == result
    assert await snapshot(db_session, b.session, b.combat, b.observer) == terminal
    assert b.rolls == rolls and b.plan.await_count == 1



async def test_paid_ready_thunderwave_preserves_movement_and_counter_receipts(
        client, db_session, authentic_absorber, combat_turn_intent, monkeypatch):
    b = await ready_wave_setup(client, db_session, authentic_absorber, combat_turn_intent, monkeypatch,
        mode='counter', trigger_rule='any_movement')
    contact = {'x': 9, 'y': 5}
    path = [{'x': 8, 'y': 5}, contact]
    rolls = [(20, 1), (8, 4), (8, 4), (6, 5), (20, 1)]
    assert await request(client, 'exact original Ready release wait', b.url + '/reaction', b.host, b.release) == b.stage
    terminal = await finish_observer(client, db_session, session=b.session, combat=b.combat, observer=b.observer,
        guest=b.guest, host=b.host, url=b.url, target_id=b.target, contact=contact, end=contact, initial_hp=96,
        opening=b.stage, original_key=f"reaction:{b.release['pending_reaction_id']}", rolls=b.draws,
        original_rolls=rolls, monkeypatch=monkeypatch)
    move = await request(client, 'completed original movement receipt', b.url + '/move', b.host, b.move)
    assert not move.get('pending_movement') and not move.get('pending_counterspell')
    assert await request(client, 'exact completed original movement', b.url + '/move', b.host, b.move) == move
    release = await request(client, 'completed Ready release', b.url + '/reaction', b.host, b.release)
    assert not release.get('pending_movement') and not release.get('pending_counterspell')
    assert await request(client, 'exact completed Ready release', b.url + '/reaction', b.host, b.release) == release
    assert await request(client, 'exact Ready declaration replay',
        b.url + '/ready-action', b.host, b.declaration) == b.declared
    assert await snapshot(db_session, b.session, b.combat, b.observer) == terminal

    result = await request(client, 'completed original Ready movement', b.url + '/ai-turn', b.host, b.ai)
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    released, = result['ready_action_results']
    assert_original_wave(released, b.target, path, 4)
    terminal = await snapshot(db_session, b.session, b.combat, b.observer)
    assert enemy(b.session, b.target)['hp_current'] == 91
    assert await request(client, 'exact completed Ready movement', b.url + '/ai-turn', b.host, b.ai) == result
    assert await snapshot(db_session, b.session, b.combat, b.observer) == terminal
    await refresh(db_session, b.caster)
    assert b.caster.spell_slots == {'1st': 1} and b.caster.concentration is None
    assert get_turn_state(b.combat, b.caster.id)['reaction_used']
    assert b.draws == rolls and b.planner.await_count == 1
