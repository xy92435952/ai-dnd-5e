"""Ready's paid declaration casts the spell; release must not reroll its surge."""
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_wild_magic_continuation_149 import (
    explicit_wild_battle, burning_battle, spell_battle, shield_battle,  # noqa: F401
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy, refresh

pytestmark = pytest.mark.integration


def declaration(caster, combat):
    from services.combat_death_save_service import turn_token
    return {'entity_id': caster.id, 'combat_id': combat.id, 'request_id': str(uuid4()),
        'expected_turn_token': turn_token(combat),
        'action_type': 'spell', 'spell_name': '魔法飞弹', 'spell_level': 1,
        'target_id': 'target', 'trigger_match': 'any_movement'}


@pytest.mark.parametrize('keep_hold', [False, True])
async def test_ready_declaration_surge_damages_now_and_keeps_or_breaks_original_hold(
        client, db_session, explicit_wild_battle, monkeypatch, keep_hold):
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, ward = explicit_wild_battle
    caster.ability_scores = {**caster.ability_scores, 'con': 30 if keep_hold else 8}
    caster.derived = {**calc_derived('Sorcerer', caster.level, caster.ability_scores,
        subclass=caster.subclass), 'hp_max': 100}
    if not keep_hold:
        from services import dnd_dice
        original_random = dnd_dice.random.randint
        monkeypatch.setattr(dnd_dice.random, 'randint', lambda low, high:
            1 if high == 20 else original_random(low, high))
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url, body = f'/game/combat/{session.id}', declaration(caster, combat)
    result = await client.post(url+'/ready-action', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 76
    assert session.game_state['enemies'][0]['hp_current'] == 76  # No held missiles released.
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert bool(caster.concentration) == keep_hold
    assert bool(combat.turn_states[caster.id].get('ready_action')) == keep_hold
    assert bool(result.json().get('ready_action')) == keep_hold
    assert result.json()['action'] == 'ready_action'
    assert not result.json().get('pending_save')
    assert not combat.turn_states[caster.id].get('pending_spell')
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 6)) == 8 and calls.count((1, 4)) == 0
    assert calls.count((0, 19)) == 1
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, caster.class_resources, calls))
    replay = await client.post(url+'/ready-action', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, caster.class_resources,
        [call.args for call in rolls.call_args_list])
    assert 'wild_magic_ready_parent' not in str(replay.json())
    if keep_hold:
        import os
        capture = os.environ.get('WILD_READY_EVIDENCE_DIR')
        if capture:
            import json
            from pathlib import Path
            history = await client.get(f'/game/sessions/{session.id}', headers=headers)
            assert history.status_code == 200, history.text
            for name, value in [('response', result.json()), ('session-get', history.json())]:
                with (Path(capture)/f'a-ready-wild-{name}.json').open('x', encoding='utf-8') as stream:
                    json.dump(value, stream, ensure_ascii=False, indent=2)
                    stream.write('\n')


async def test_closed_candidate_retains_old_ready_declaration_without_surge_draw(
        client, db_session, explicit_wild_battle, monkeypatch):
    from services import combat_fireball_target_service as fire
    session, caster, combat, headers, ward = explicit_wild_battle
    monkeypatch.setattr(fire, 'FIREBALL_SPREAD_RULE', None)
    rolls = dice_spy(monkeypatch)
    response = await client.post(f'/game/combat/{session.id}/ready-action', headers=headers,
        json=declaration(caster, combat))
    assert response.status_code == 200 and response.json()['ready_action'], response.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 100 and caster.class_resources['tides_of_chaos_used']
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and rolls.call_count == 0


@pytest.mark.parametrize('choice_kind', ['save', 'absorb'])
async def test_ready_child_human_choice_preserves_declaration_receipt_and_original_facts(
        client, db_session, explicit_wild_battle, monkeypatch, choice_kind):
    session, caster, combat, headers, ward = explicit_wild_battle
    caster.ability_scores = {**caster.ability_scores, 'con': 30}
    if choice_kind == 'save':
        ward.char_class, ward.level = 'Fighter', 9
        ward.class_resources = {'indomitable_remaining': 1}
    else:
        ward.known_spells = ward.prepared_spells = ['Absorb Elements']
        ward.spell_slots = {'1st': 2}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url, body = f'/game/combat/{session.id}', declaration(caster, combat)
    waiting = await client.post(url+'/ready-action', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    await refresh(db_session, session, caster, ward, combat)
    original = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    assert original['save_resolution']['origin']['source'] == 'ready_wild_magic'
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert caster.hp_current == ward.hp_current == 100
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).json() == waiting.json()
    snapshot = (await client.get(url, headers=headers)).json()
    key = 'pending_indomitable' if choice_kind == 'save' else 'pending_attack_reaction'
    prompt = snapshot['turn_states'][ward.id][key]
    answer = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'decline' if choice_kind == 'save' else 'absorb_elements'}
    caster.ability_scores = {**caster.ability_scores, 'cha': 30}
    caster.equipment = {}
    await db_session.commit()
    resolved = await client.post(url+'/reaction', headers=headers, json=answer)
    assert resolved.status_code == 200 and not resolved.json().get('pending_save'), resolved.text
    final = await client.post(url+'/ready-action', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['action'] == 'ready_action', final.text
    assert final.json()['ready_action'] and not final.json().get('pending_save')
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == 76 and ward.hp_current == (88 if choice_kind == 'absorb' else 76)
    assert session.game_state['enemies'][0]['hp_current'] == 76
    assert [c.args for c in rolls.call_args_list].count((0, 19)) == 1
    assert [c.args for c in rolls.call_args_list].count((1, 6)) == 8
    frozen = deepcopy((combat.turn_states, session.game_state, session.combat_revision,
        caster.spell_slots, ward.spell_slots, rolls.call_count))
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == resolved.json()
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).json() == final.json()
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (combat.turn_states, session.game_state, session.combat_revision,
        caster.spell_slots, ward.spell_slots, rolls.call_count)


async def test_ready_child_counterspell_cancels_only_surge_and_hold_releases_without_second_draw(
        client, db_session, explicit_wild_battle, monkeypatch, combat_turn_intent):
    session, caster, combat, headers, ward = explicit_wild_battle
    ward.char_class, ward.level = 'Wizard', 7
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 2}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url, body = f'/game/combat/{session.id}', declaration(caster, combat)
    body['target_id'] = ward.id
    first = await client.post(url+'/ready-action', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_counterspell'], first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['spell_name'] == '魔法飞弹'
    decline = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    second = await client.post(url+'/reaction', headers=headers, json=decline)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['spell_name'] == '火球术'
    counter = {**decline, 'reaction_type': 'counterspell', 'spell_slot_level': 3,
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=counter)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    final = await client.post(url+'/ready-action', headers=headers, json=body)
    assert final.json()['ready_action'] and final.json()['wild_magic_surge']['fireball_result']['status'] == 'countered'
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 100 and caster.concentration
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and ward.spell_slots == {'3rd': 1}
    assert (await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))).status_code == 200
    movement = {'entity_id': ward.id, 'to_x': 5, 'to_y': 8, **await combat_turn_intent(session.id)}
    moved = await client.post(url+'/move', headers=headers, json=movement)
    assert moved.status_code == 200 and moved.json().get('pending_movement'), moved.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': ward.id, 'ready_spell_target_ids': [ward.id]*3,
        'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=release)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.hp_current == 100
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and not caster.concentration
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((0, 19)) == 1 and calls.count((1, 4)) == 1 and calls.count((1, 6)) == 0
    frozen = deepcopy((combat.turn_states, session.game_state, session.combat_revision, calls))
    for request in (decline, counter, release):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).json() == final.json()
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (combat.turn_states, session.game_state, session.combat_revision,
        [call.args for call in rolls.call_args_list])


@pytest.mark.parametrize('legacy', [False, True])
async def test_ready_counter_wait_preserves_original_wild_snapshot_or_old_paid_semantics(
        client, db_session, explicit_wild_battle, monkeypatch, legacy):
    from services import dnd_dice
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, caster, combat, headers, ward = explicit_wild_battle
    ward.char_class, ward.level = 'Wizard', 7
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 2}
    await db_session.commit()
    old_random = dnd_dice.random.randint
    monkeypatch.setattr(dnd_dice.random, 'randint', lambda low, high:
        16 if high == 20 else old_random(low, high))
    rolls = dice_spy(monkeypatch)
    url, body = f'/game/combat/{session.id}', declaration(caster, combat)
    first = await client.post(url+'/ready-action', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_counterspell'], first.text
    await refresh(db_session, session, caster, combat)
    state = read_gameplay_state(session)
    window = next(iter(state.adjudication.instant_counter_windows.values()))
    old_dc = window.cast_state['wild_magic_declaration_snapshot']['derived']['spell_save_dc']
    if legacy:
        window.cast_state.pop('wild_magic_declaration_snapshot')
        write_gameplay_state(session, state)
    caster.ability_scores = {**caster.ability_scores, 'cha': 30}
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    replies = []
    for index in range(1 if legacy else 2):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_spell_reaction']
        answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'pending_reaction_id': prompt['pending_reaction_id']}
        result = await client.post(url+'/reaction', headers=headers, json=answer)
        assert result.status_code == 200, result.text
        replies.append(answer)
    assert not result.json()['pending_save'], result.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == (100 if legacy else 88)
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and ward.spell_slots == {'3rd': 2}
    final = await client.post(url+'/ready-action', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['ready_action'], final.text
    if not legacy:
        rows = final.json()['wild_magic_surge']['fireball_result']['target_results']
        assert all(row['save']['dc'] == old_dc and row['save']['success'] for row in rows)
    calls = [c.args for c in rolls.call_args_list]
    assert calls.count((0, 19)) == (0 if legacy else 1)
    assert calls.count((1, 6)) == (0 if legacy else 8)
    for answer in replies:
        response = await client.post(url+'/reaction', headers=headers, json=answer)
        assert response.status_code == 200 and not response.json()['pending_save'], response.text
    assert rolls.call_count == len(calls)


async def test_new_ready_without_wild_eligibility_cannot_gain_surge_at_release(
        client, db_session, explicit_wild_battle, monkeypatch, combat_turn_intent):
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, ward = explicit_wild_battle
    caster.subclass = 'Draconic Bloodline'
    caster.derived = {**calc_derived('Sorcerer', caster.level, caster.ability_scores,
        subclass=caster.subclass), 'hp_max': 100}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url, body = f'/game/combat/{session.id}', declaration(caster, combat)
    body['target_id'] = ward.id
    declared = await client.post(url+'/ready-action', headers=headers, json=body)
    assert declared.status_code == 200 and declared.json()['ready_action'], declared.text
    assert rolls.call_count == 0
    await refresh(db_session, caster, combat)
    # Trusted fixture change: releasing paid magic must retain original eligibility.
    caster.subclass = 'Wild Magic'
    caster.derived = {**calc_derived('Sorcerer', caster.level, caster.ability_scores,
        subclass=caster.subclass), 'hp_max': 100}
    await db_session.commit()
    assert (await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))).status_code == 200
    moved = await client.post(url+'/move', headers=headers, json={
        'entity_id': ward.id, 'to_x': 5, 'to_y': 8, **await combat_turn_intent(session.id)})
    assert moved.status_code == 200 and moved.json().get('pending_movement'), moved.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': ward.id, 'ready_spell_target_ids': [ward.id]*3,
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.hp_current == 100
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((0, 19)) == 0 and calls.count((1, 4)) == 1
    assert caster.class_resources['tides_of_chaos_used']


async def test_ready_wild_return_keeps_ready_command_identity_after_arrival_choice(
        client, db_session, explicit_wild_battle, monkeypatch):
    from models import Character
    from services import dnd_dice
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, ward = explicit_wild_battle
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        name='Ready Wild passenger', race='Human', char_class='Fighter', level=13,
        is_player=False, hp_current=60, ability_scores=dict(str=10,dex=10,con=10,int=10,wis=10,cha=10),
        derived={'hp_max': 60, 'ac': 10}, proficient_saves=['int', 'wis'],
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '11_8': {'type': 'hazard', 'label': 'Ready return jet',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 15,
        'save_ability': 'dex', 'half_on_save': True}}
    ward.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='ready-wild-existing-banishment')
    await db_session.commit()
    old_random = dnd_dice.random.randint
    monkeypatch.setattr(dnd_dice.random, 'randint', lambda low, high:
        1 if high == 20 else old_random(low, high))
    rolls = dice_spy(monkeypatch)
    url, body = f'/game/combat/{session.id}', declaration(caster, combat)
    waiting = await client.post(url+'/ready-action', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json().get('return_spell'), waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == passenger.id
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).json() == waiting.json()
    answer = {'character_id': passenger.id, 'combat_id': combat.id,
        'reaction_type': 'decline', 'pending_reaction_id': prompt['pending_reaction_id']}
    calls = rolls.call_count
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    original = await client.post(url+'/ready-action', headers=headers, json=body)
    assert original.status_code == 200 and original.json()['action'] == 'ready_action', original.text
    assert original.json()['ready_action'] is None
    assert original.json()['wild_magic_surge']['fireball_result']['damage'] == 72
    await refresh(db_session, session, caster, ward, passenger, combat)
    assert caster.hp_current == ward.hp_current == 76 and passenger.hp_current == 57
    assert session.game_state['enemies'][0]['hp_current'] == 76
    assert not caster.concentration and not ward.concentration
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert rolls.call_count == calls
    frozen = deepcopy((combat.turn_states, session.game_state, session.combat_revision))
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).json() == original.json()
    await refresh(db_session, session, combat)
    assert frozen == (combat.turn_states, session.game_state, session.combat_revision)
