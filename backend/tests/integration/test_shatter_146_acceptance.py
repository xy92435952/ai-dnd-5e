"""Independent Shatter HTTP contracts; only axial/adjacent cells are used.

Enemy Ready is a trusted already-paid fixture, not an autonomous declaration UI.
"""
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import Character, GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration
NAME = '碎裂术'
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', 'shatter_inorganic_ids', 'ai_spell_continuation',
    'pending_ready_spell_hit', 'condition_sources', '_object_bindings'}


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


def assert_public(value):
    if isinstance(value, dict):
        assert not (PRIVATE & value.keys()), PRIVATE & value.keys()
        for item in value.values():
            assert_public(item)
    elif isinstance(value, list):
        for item in value:
            assert_public(item)


def dice_spy(monkeypatch):
    from services import dnd_dice
    spy = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', spy)
    return spy


@pytest.fixture
async def shatter_battle(db_session, shield_battle, monkeypatch):
    session, caster, combat, headers, body, ward = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = {**calc_derived('Wizard', 5, caster.ability_scores), 'hp_max': 100}
    caster.hp_current = ward.hp_current = 100
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = [NAME]
    caster.spell_slots = {'1st': 3, '2nd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    ward.known_spells = ward.prepared_spells = []
    ward.class_resources = {}
    set_character_control(session, ward, user_id=caster.user_id)
    combat.grid_data = {f'{x}_{y}': 'floor' for x in range(20) for y in range(12)}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5},
        ward.id: {'x': 1, 'y': 6}, 'target': {'x': 8, 'y': 5}}
    enemy = {**session.game_state['enemies'][0], 'inorganic_body': False,
        'conditions': [], 'condition_durations': {}, 'ability_scores': {'con': 10},
        'derived': {'hp_max': 100, 'ac': 10, 'ability_modifiers': {'con': 0}}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    body.update(spell_name=NAME, spell_level=2, target_ids=['target'], aoe_center='8_5')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def ai_setup(db, battle, monkeypatch, kind):
    from services import ai_combat_agent
    session, caster, combat, _, _, ward = battle
    cells = [(8, 5), (9, 5), (7, 5), (8, 6), (8, 4)]
    targets = []
    if kind == 'enemy':
        caster.known_spells = caster.prepared_spells = []
        targets = [caster, ward]
        for number in range(3):
            actor = Character(id=f'c146-target-{uuid4()}', session_id=session.id,
                user_id=caster.user_id, is_player=False, name=f'C146 companion {number}',
                char_class='Wizard', race='Human', level=5, hp_current=100,
                ability_scores=deepcopy(caster.ability_scores),
                derived={'hp_max': 100, 'ac': 10, 'speed': 30},
                known_spells=[], prepared_spells=[], spell_slots={},
                equipment={}, conditions=[], condition_durations={}, class_resources={})
            db.add(actor)
            targets.append(actor)
        await db.flush()
        for actor in targets:
            set_character_control(session, actor, user_id=caster.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [a.id for a in targets[1:]],
            'enemies': [{'id': 'target', 'name': 'C146 area mage', 'hp_current': 100,
                'level': 5, 'known_spells': [NAME], 'spell_slots': {'2nd': 2},
                'equipment': {'gear': ['Component Pouch']}, 'conditions': [],
                'inorganic_body': False,
                'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}}]}
        combat.turn_order = [{'character_id': 'target', 'is_enemy': True},
            *[{'character_id': a.id, 'is_player': True} for a in targets]]
        combat.entity_positions = {'target': {'x': 1, 'y': 5},
            **{a.id: {'x': x, 'y': y} for a, (x, y) in zip(targets, cells)}}
        target_id = caster.id
    else:
        set_character_control(session, caster, user_id=None)
        enemies = [{**deepcopy(session.game_state['enemies'][0]),
            'id': 'target' if number == 0 else f'c146-enemy-{number}',
            'name': f'C146 creature {number}'} for number in range(5)]
        session.game_state = {**session.game_state, 'enemies': enemies}
        combat.turn_order = [{'character_id': caster.id, 'is_player': False},
            {'character_id': ward.id, 'is_player': True},
            *[{'character_id': e['id'], 'is_enemy': True} for e in enemies]]
        combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, ward.id: {'x': 1, 'y': 6},
            **{e['id']: {'x': x, 'y': y} for e, (x, y) in zip(enemies, cells)}}
        target_id = 'target'
    combat.current_turn_index = 0
    await db.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': target_id, 'spell_level': 2, 'aoe_center': '8_5', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    return targets, decision


@pytest.mark.parametrize('kind', ['enemy', 'companion'])
async def test_ai_area_has_all_five_actual_recipients_and_one_damage_roll(client,
        db_session, shatter_battle, monkeypatch, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shatter_battle
    targets, decision = await ai_setup(db_session, shatter_battle, monkeypatch, kind)
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    response = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert response.json()['dice_result']['type'] == 'ai_spell', response.text
    await refresh(db_session, session, combat, caster, ward, *targets)
    hp = [a.hp_current for a in targets] if kind == 'enemy' else [
        a['hp_current'] for a in session.game_state['enemies']]
    assert hp == [91] * 5, hp
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 3
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 5
    assert (session.game_state['enemies'][0]['spell_slots']['2nd']
        if kind == 'enemy' else caster.spell_slots['2nd']) == 1
    assert decision.await_count == 1
    assert_public(response.json())
    for route in (url, f'/game/sessions/{session.id}'):
        snapshot = await client.get(route, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert_public(snapshot.json())


async def test_ai_saved_save_transfers_driver_then_completes_parent_once(client,
        db_session, shatter_battle, monkeypatch, combat_server_dice, combat_turn_intent):
    session, caster, combat, headers, _, ward = shatter_battle
    targets, decision = await ai_setup(db_session, shatter_battle, monkeypatch, 'enemy')
    guest = User(id=str(uuid4()), username='c146-driver-'+uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id = guest.id
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=caster.user_id,
            character_id=caster.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id,
            character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    await refresh(db_session, session, combat, *targets)
    assert [a.hp_current for a in targets] == [100] * 5
    assert session.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert_public(waiting.json())
    transferred = await client.post(f'/game/rooms/{session.id}/transfer', headers=headers,
        json={'new_host_user_id': guest.id})
    assert transferred.status_code == 200, transferred.text
    count = rolls.call_count
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 403
    held = await client.post(url+'/ai-turn', headers=guest_headers, json=command)
    # Existing pure-save/CON AI roots remain guarded; the saved choice is resumed
    # by its current operator through GET + reaction, not by recasting the turn.
    assert held.status_code == 409, held.text
    assert rolls.call_count == count and decision.await_count == 1
    public = await client.get(url, headers=guest_headers)
    assert_public(public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    final = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert_public(final.json())
    await refresh(db_session, session, combat, *targets)
    assert [a.hp_current for a in targets] == [91] * 5
    assert ward.class_resources['indomitable_remaining'] == 2
    assert not any(state.get('ai_spell_continuation') or state.get('pending_indomitable')
        for state in combat.turn_states.values())
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, [a.hp_current for a in targets]))
    count = rolls.call_count
    replay = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert_public(replay.json())
    old_turn = await client.post(url+'/ai-turn', headers=guest_headers, json=command)
    assert old_turn.status_code == 409, old_turn.text
    await refresh(db_session, session, combat, *targets)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, [a.hp_current for a in targets])
    assert rolls.call_count == count and decision.await_count == 1
    history = await client.get(f'/game/sessions/{session.id}', headers=guest_headers)
    assert history.status_code == 200
    assert_public(history.json())
    next_turn = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert next_turn.status_code == 200, next_turn.text


async def test_ready_declaration_history_keeps_public_area_but_not_paid_snapshot(
        client, db_session, shatter_battle, monkeypatch):
    session, caster, combat, headers, _, ward = shatter_battle
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': ward.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': NAME, 'spell_level': 2, 'aoe_center': '8_5',
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    result = await client.post(url+'/ready-action', headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert_public(result.json())
    await refresh(db_session, session, caster, combat)
    ready = combat.turn_states[caster.id]['ready_action']
    assert ready['area_spell_policy'] == 1
    assert ready['aoe_center'] == '8_5' and ready['target_id'] == ward.id
    assert ready['area_cast_snapshot']['spell_context']['spell_save_dc'] == caster.derived['spell_save_dc']
    assert caster.spell_slots['2nd'] == 1 and rolls.call_count == 0
    logs = list((await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars())
    log = next(row for row in logs if (row.dice_result or {}).get('type') == 'ready_action_declared')
    raw = deepcopy(log.dice_result)
    assert raw['ready_action']['area_cast_snapshot'] == ready['area_cast_snapshot']
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    replay = await client.post(url+'/ready-action', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    for route in (url, f'/game/sessions/{session.id}', f'/game/sessions/{session.id}'):
        response = await client.get(route, headers=headers)
        assert response.status_code == 200, response.text
        assert_public(response.json())
        assert '8_5' in response.text
    await refresh(db_session, session, caster, combat, log)
    assert log.dice_result == raw
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert rolls.call_count == 0


async def test_ai_area_concentration_pauses_after_all_injuries_and_never_runs_legacy_con_again(
        client, db_session, shatter_battle, monkeypatch, combat_server_dice):
    session, caster, combat, headers, _, _ = shatter_battle
    targets, decision = await ai_setup(db_session, shatter_battle, monkeypatch, 'enemy')
    caster.char_class, caster.subclass, caster.level = 'Fighter', None, 13
    caster.ability_scores = {**caster.ability_scores, 'con': 10}
    caster.derived = {**calc_derived('Fighter', 13, caster.ability_scores), 'hp_max': 100}
    caster.class_resources = {'indomitable_remaining': 2}
    caster.concentration = 'Bless'
    await db_session.commit()
    combat_server_dice(d20=[20, 20, 20, 20, 20, 1, 20], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_concentration'), waiting.text
    assert waiting.json()['damage'] == 20
    assert {row['target_id']: row['damage'] for row in waiting.json()['target_results']} == {
        actor.id: 4 for actor in targets}
    await refresh(db_session, session, combat, *targets)
    assert [actor.hp_current for actor in targets] == [96] * 5
    assert caster.concentration == 'Bless'
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 6
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 3
    assert_public(waiting.json())
    count = rolls.call_count
    held = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert held.status_code == 409, held.text  # Retain the existing pure-CON AI-root boundary.
    assert rolls.call_count == count and decision.await_count == 1
    public = (await client.get(url, headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][caster.id]['pending_indomitable']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    finished = await client.post(url+'/reaction', headers=headers, json=answer)
    assert finished.status_code == 200 and not finished.json().get('pending_concentration'), finished.text
    await refresh(db_session, session, combat, *targets)
    assert [actor.hp_current for actor in targets] == [96] * 5
    assert caster.concentration == 'Bless' and caster.class_resources['indomitable_remaining'] == 1
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 7
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 3
    assert not any(state.get('pending_indomitable') or state.get('ai_spell_continuation')
        for state in combat.turn_states.values())
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, [actor.hp_current for actor in targets], caster.class_resources))
    count = rolls.call_count
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and not replay.json().get('pending_concentration'), replay.text
    assert_public(replay.json())
    old_turn = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert old_turn.status_code == 409, old_turn.text
    await refresh(db_session, session, combat, *targets)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, [actor.hp_current for actor in targets], caster.class_resources)
    assert rolls.call_count == count and decision.await_count == 1


async def test_enemy_ready_fixed_area_does_not_retarget_the_movement_trigger(client,
        db_session, shatter_battle, monkeypatch, combat_server_dice):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service
    session, caster, combat, headers, _, mover = shatter_battle
    caster.known_spells = caster.prepared_spells = ['Absorb Elements']
    derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}
    enemy = {'id': 'target', 'name': 'C146 held Shatter', 'hp_current': 100, 'level': 5,
        'known_spells': [NAME], 'spell_slots': {'2nd': 1}, 'derived': derived,
        'conditions': [], 'inorganic_body': False,
        'concentration': build_ready_spell_concentration_name(NAME)}
    ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=2,
        trigger_match='any_movement', slot_already_consumed=True,
        slot_key='2nd', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_center='8_5',
        area_cast_snapshot=capture_area_cast(enemy, spell_service.get(NAME), 2, derived))
    enemy['derived'] = {**derived, 'spell_save_dc': 99}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.turn_states = {'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, caster.id: {'x': 8, 'y': 5},
        mover.id: {'x': 12, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'combat_id': combat.id, 'to_x': 11, 'to_y': 5,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    public = await client.get(url, headers=headers)
    assert_public(public.json())
    prompt = public.json()['turn_states'][caster.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    assert not public.json()['turn_states'][mover.id].get('pending_attack_reaction')
    answer = choice(caster, combat, prompt, 'absorb_elements')
    finished = await client.post(url+'/reaction', headers=headers, json=answer)
    assert finished.status_code == 200 and not finished.json().get('pending_save'), finished.text
    original = await client.post(url+'/move', headers=headers, json=movement)
    assert original.status_code == 200 and not original.json().get('pending_movement'), original.text
    outcome = original.json()['ready_action_results'][0]
    assert {r['target_id']: r['damage'] for r in outcome['target_results']} == {caster.id: 4}
    await refresh(db_session, session, caster, mover, combat)
    assert caster.hp_current == 96 and mover.hp_current == 100
    assert caster.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 1}
    assert combat.entity_positions[mover.id] == {'x': 11, 'y': 5}
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    count = rolls.call_count
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == original.json()
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == finished.json()
    assert rolls.call_count == count
    for value in (waiting.json(), finished.json(), original.json()):
        assert_public(value)


async def test_ready_can_declare_distant_center_then_move_into_range_before_real_release(
        client, db_session, shatter_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, mover = shatter_battle
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5},
        mover.id: {'x': 1, 'y': 6}, 'target': {'x': 15, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': NAME, 'spell_level': 2, 'aoe_center': '15_5',
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    # The center is valid on the map but 70 feet away at declaration.
    prepared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    await refresh(db_session, caster, combat)
    ready = deepcopy(combat.turn_states[caster.id]['ready_action'])
    original_snapshot = deepcopy(ready['area_cast_snapshot'])
    assert ready['aoe_center'] == '15_5' and ready['target_id'] == mover.id
    assert original_snapshot['spell_context']['spell_save_dc'] == caster.derived['spell_save_dc']
    assert 'area_plan' not in ready  # Membership is formed at release, not declaration.
    assert caster.spell_slots['2nd'] == 1 and rolls.call_count == 0
    assert (await client.post(url+'/ready-action', headers=headers, json=declaration)).json() == prepared.json()
    await refresh(db_session, caster)
    assert caster.spell_slots['2nd'] == 1 and rolls.call_count == 0

    # A real same-turn move brings that exact saved center to 60 feet.
    approach = {'entity_id': caster.id, 'to_x': 3, 'to_y': 5,
        **await combat_turn_intent(session.id)}
    moved_caster = await client.post(url+'/move', headers=headers, json=approach)
    assert moved_caster.status_code == 200 and not moved_caster.json().get('pending_movement'), moved_caster.text
    await refresh(db_session, caster, combat)
    assert combat.entity_positions[caster.id] == {'x': 3, 'y': 5}
    assert combat.turn_states[caster.id]['ready_action']['area_cast_snapshot'] == original_snapshot
    assert caster.spell_slots['2nd'] == 1 and rolls.call_count == 0
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 2, 'to_y': 6,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    public = (await client.get(url, headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    result = parent.json()['ready_action_results'][0]
    assert {row['target_id']: row['damage'] for row in result['target_results']} == {'target': 9}
    await refresh(db_session, session, caster, mover, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert caster.hp_current == mover.hp_current == 100
    assert caster.spell_slots['2nd'] == 1 and caster.concentration is None
    assert combat.entity_positions[mover.id] == {'x': 2, 'y': 6}
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 3
    final_get = (await client.get(url, headers=headers)).json()
    assert not final_get['reaction_pending']
    assert_public(final_get)
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, mover.hp_current))
    count = rolls.call_count
    for route, request, expected in (('/reaction', answer, released.json()),
            ('/move', movement, parent.json()), ('/ready-action', declaration, prepared.json())):
        replay = await client.post(url+route, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == expected, replay.text
        assert_public(replay.json())
    await refresh(db_session, session, caster, mover, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, mover.hp_current)
    assert rolls.call_count == count

