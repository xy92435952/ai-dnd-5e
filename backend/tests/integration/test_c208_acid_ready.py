"""Acid Splash Ready release uses explicit adjacent targets and one paid parent."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def acid_ready(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, _ = spell_battle
    caster.cantrips = ['Acid Splash']
    caster.level = 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    mover = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Acid trigger', char_class='Fighter', race='Human', level=1, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    db_session.add(mover)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id]}
    combat.turn_order = [combat.turn_order[0], {'character_id': mover.id, 'name': mover.name}, combat.turn_order[1]]
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, mover.id: {'x': 8, 'y': 5}, 'target': {'x': 7, 'y': 6}}
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, mover


async def release_prompt(client, db_session, battle, combat_turn_intent):
    session, caster, combat, headers, mover = battle
    url = f'/game/combat/{session.id}'
    ready = await client.post(url + '/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': mover.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '酸液飞溅', 'spell_level': 0,
        'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    request = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{mover.id}', 'request_id': str(uuid4())}
    moved = await client.post(url + '/move', headers=headers, json=request)
    assert moved.status_code == 200 and moved.json().get('pending_movement'), moved.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][caster.id]['pending_ready_trigger']
    return url, request, prompt


@pytest.mark.parametrize('targets', ['one', 'two'])
async def test_ready_acid_one_or_two_explicit_targets_saved_level_and_replay(client, db_session,
        acid_ready, combat_turn_intent, combat_server_dice, targets):
    session, caster, combat, headers, mover = acid_ready
    url, move_request, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    selection = prompt['release_targets']
    assert selection['required_target_id'] == mover.id and selection['max_targets'] == 2
    assert {row['id'] for row in selection['candidates']} == {mover.id, 'target'}
    await db_session.refresh(caster)
    caster.level = 17
    await db_session.commit()
    combat_server_dice(d20=[1, 20], damage=[3])
    request = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, 'target'] if targets == 'two' else [mover.id]}
    released = await client.post(url + '/reaction', headers=headers, json=request)
    assert released.status_code == 200, released.text
    finished = await client.post(url + '/move', headers=headers, json=move_request)
    assert finished.status_code == 200 and not finished.json().get('pending_movement'), finished.text
    outcome = finished.json()['ready_action_results'][0]
    assert outcome['damage'] == 6, finished.text
    rows = outcome['target_results']
    assert [row['target_id'] for row in rows] == request['ready_spell_target_ids']
    assert [row['damage'] for row in rows] == ([6, 0] if targets == 'two' else [6])
    assert outcome['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert (await client.post(url + '/move', headers=headers, json=move_request)).json() == finished.json()
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == released.json()
    await db_session.refresh(mover)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert mover.hp_current == 94 and session.game_state['enemies'][0]['hp_current'] == 100
    assert caster.spell_slots == {'1st': 3} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('pending_spell')


@pytest.mark.parametrize('invalid', ['missing_trigger', 'duplicate', 'nonadjacent', 'invisible'])
async def test_ready_acid_invalid_second_target_preserves_original_paid_hold(client, db_session,
        acid_ready, combat_turn_intent, invalid):
    session, caster, combat, headers, mover = acid_ready
    url, _, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    ids = [mover.id, 'target']
    if invalid == 'missing_trigger':
        ids = ['target']
    elif invalid == 'duplicate':
        ids = [mover.id, mover.id]
    elif invalid == 'nonadjacent':
        await db_session.refresh(combat)
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 10, 'y': 5}}
    else:
        await db_session.refresh(session)
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['conditions'] = ['invisible']
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': ids})
    assert rejected.status_code == (409 if invalid == 'missing_trigger' else 400), rejected.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    assert caster.concentration and caster.spell_slots == {'1st': 3}
    assert combat.turn_states[caster.id]['ready_action']
    assert not combat.turn_states[caster.id].get('reaction_used')
    assert mover.hp_current == 100


async def test_ready_acid_second_target_concentration_resumes_without_repeating_first_damage(client,
        db_session, acid_ready, combat_turn_intent, combat_server_dice):
    session, caster, combat, headers, mover = acid_ready
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Concentrating second', char_class='Fighter', race='Human', level=9, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 1},
        concentration='Bless', equipment={})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 12, 'y': 8}, second.id: {'x': 7, 'y': 6}}
    await db_session.commit()
    url, move_request, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    combat_server_dice(d20=[1, 1, 1, 20], damage=[3])
    release = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, second.id]}
    start = await client.post(url + '/reaction', headers=headers, json=release)
    assert start.status_code == 200 and start.json().get('pending_save'), start.text
    snapshot = (await client.get(url, headers=headers)).json()
    initial = snapshot['turn_states'][second.id]['pending_indomitable']
    decline = {'character_id': second.id, 'combat_id': combat.id,
        'pending_reaction_id': initial['pending_reaction_id'], 'reaction_type': 'decline'}
    after_save = await client.post(url + '/reaction', headers=headers, json=decline)
    assert after_save.status_code == 200 and after_save.json().get('pending_concentration'), after_save.text
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == second.hp_current == 94
    snapshot = (await client.get(url, headers=headers)).json()
    concentration = snapshot['turn_states'][second.id]['pending_indomitable']
    assert concentration['pending_reaction_id'] != initial['pending_reaction_id']
    choose = {'character_id': second.id, 'combat_id': combat.id,
        'pending_reaction_id': concentration['pending_reaction_id'], 'reaction_type': 'indomitable'}
    done = await client.post(url + '/reaction', headers=headers, json=choose)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    finish = await client.post(url + '/move', headers=headers, json=move_request)
    assert finish.status_code == 200 and not finish.json().get('pending_movement'), finish.text
    rows = finish.json()['ready_action_results'][0]['target_results']
    assert [row['target_id'] for row in rows] == [mover.id, second.id]
    assert [row['damage'] for row in rows] == [6, 6]
    assert (await client.post(url + '/reaction', headers=headers, json=choose)).json() == done.json()
    assert (await client.post(url + '/move', headers=headers, json=move_request)).json() == finish.json()
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == second.hp_current == 94
    assert second.class_resources['indomitable_remaining'] == 0
    assert second.concentration == 'Bless'
    # A completed child must release the public lock as well as its dialog;
    # otherwise the original move replays successfully but no new action works.
    current = (await client.get(url, headers=headers)).json()
    assert not current['reaction_pending']
    await db_session.refresh(combat)
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
    for request in (release, decline, choose):
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200, replay.text
        for flag in ('pending_save', 'pending_defense', 'pending_concentration',
                     'pending_after_damage', 'pending_movement', 'awaiting_attack'):
            assert not replay.json().get(flag), (flag, replay.json())
        assert not replay.json().get('reaction_prompt')
    next_move = {**move_request, 'to_x': 6, 'to_y': 5, 'request_id': str(uuid4())}
    continued = await client.post(url + '/move', headers=headers, json=next_move)
    assert continued.status_code == 200 and not continued.json().get('pending_movement'), continued.text
    await db_session.refresh(mover)
    await db_session.refresh(second)
    await db_session.refresh(combat)
    assert mover.hp_current == second.hp_current == 94
    assert combat.turn_states[mover.id]['movement_used'] == 2


async def test_ready_acid_concentration_resume_rebuilds_next_target_frame(client,
        db_session, acid_ready, combat_turn_intent, combat_server_dice):
    session, caster, combat, headers, mover = acid_ready
    from services.character_control_service import set_character_control
    mover.level = 13
    mover.concentration = 'Bless'
    mover.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, mover, user_id=caster.user_id)
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Second concentrating target', char_class='Fighter', race='Human', level=13, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2},
        concentration='Fly', equipment={})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id]}
    set_character_control(session, second, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 12, 'y': 8}, second.id: {'x': 7, 'y': 6}}
    await db_session.commit()
    url, move_request, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    combat_server_dice(d20=[1, 1, 1, 19, 1, 20], damage=[3])
    release = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, second.id]}
    response = await client.post(url + '/reaction', headers=headers, json=release)
    assert response.status_code == 200 and response.json().get('pending_save'), response.text
    choices = []
    for target in (mover, second):
        current = (await client.get(url, headers=headers)).json()
        pending = current['turn_states'][target.id]['pending_indomitable']
        request = {'character_id': target.id, 'combat_id': combat.id,
            'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'decline'}
        choices.append(request)
        response = await client.post(url + '/reaction', headers=headers, json=request)
        assert response.status_code == 200, response.text
    assert response.json()['pending_concentration']
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == second.hp_current == 94
    for index, target in enumerate((mover, second)):
        current = (await client.get(url, headers=headers)).json()
        pending = current['turn_states'][target.id]['pending_indomitable']
        request = {'character_id': target.id, 'combat_id': combat.id,
            'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'indomitable'}
        choices.append(request)
        response = await client.post(url + '/reaction', headers=headers, json=request)
        assert response.status_code == 200, response.text
        current = (await client.get(url, headers=headers)).json()
        await db_session.refresh(combat)
        frame = combat.turn_states[caster.id].get('pending_ready_spell_hit')
        if index == 0:
            next_pending = current['turn_states'][second.id]['pending_indomitable']
            assert current['reaction_pending'] and response.json()['pending_concentration']
            assert frame['pending_reaction_id'] == next_pending['pending_reaction_id'] != request['pending_reaction_id']
            assert frame['target_id'] == second.id
        else:
            assert not current['reaction_pending'] and not frame
    for request in [release, *choices]:
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200, replay.text
        assert not any(replay.json().get(key) for key in ('pending_save', 'pending_defense',
            'pending_concentration', 'pending_after_damage', 'pending_movement', 'reaction_prompt'))
    next_move = {**move_request, 'to_x': 6, 'to_y': 5, 'request_id': str(uuid4())}
    continued = await client.post(url + '/move', headers=headers, json=next_move)
    assert continued.status_code == 200 and not continued.json().get('pending_movement'), continued.text
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == second.hp_current == 94
    assert mover.class_resources['indomitable_remaining'] == second.class_resources['indomitable_remaining'] == 1
    assert mover.concentration == 'Bless' and second.concentration == 'Fly'


@pytest.mark.parametrize('reaction', ['decline', 'absorb_elements'])
@pytest.mark.parametrize('later_absence', [False, True])
async def test_ready_acid_second_target_damage_choice_keeps_first_result(client, db_session,
        acid_ready, combat_turn_intent, combat_server_dice, reaction, later_absence):
    session, caster, combat, headers, mover = acid_ready
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Second acid ward', char_class='Wizard', race='Human', level=3, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': 1},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 12, 'y': 8}, second.id: {'x': 7, 'y': 6}}
    await db_session.commit()
    url, move_request, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    combat_server_dice(d20=[1], damage=[3])
    start = await client.post(url + '/reaction', headers=headers, json={
        'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, second.id]})
    assert start.status_code == 200 and start.json().get('pending_movement'), start.text
    assert start.json()['reaction_prompt']['reactor_character_id'] == second.id
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == second.hp_current == 100
    snapshot = (await client.get(url, headers=headers)).json()
    ward = snapshot['turn_states'][second.id]['pending_attack_reaction']
    assert ward['reactor_character_id'] == second.id
    request = {'character_id': second.id, 'combat_id': combat.id,
        'pending_reaction_id': ward['pending_reaction_id'], 'reaction_type': reaction}
    if later_absence:
        from services.combat_banishment_service import begin_banishment
        await db_session.refresh(session)
        await db_session.refresh(combat)
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['concentration'] = 'Banishment'
        session.game_state = {**session.game_state, 'enemies': enemies}
        await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
            target_ids=[caster.id], spell_level=4, cast_id=str(uuid4()))
        await db_session.commit()
        combat_server_dice(d20=[20], damage=[6])
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json().get('pending_defense'), done.text
    finish = await client.post(url + '/move', headers=headers, json=move_request)
    assert finish.status_code == 200 and not finish.json().get('pending_movement'), finish.text
    rows = finish.json()['ready_action_results'][0]['target_results']
    expected = [6, 3 if reaction == 'absorb_elements' else 6]
    assert [row['target_id'] for row in rows] == [mover.id, second.id]
    assert [row['damage'] for row in rows] == expected
    assert finish.json()['ready_action_results'][0]['damage'] == sum(expected)
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == 94 and second.hp_current == 100 - expected[1]
    assert second.spell_slots['1st'] == (0 if reaction == 'absorb_elements' else 1)


async def enemy_ready_move(db, battle, target_ids):
    """Enemy Ready has no public declaration route; restore its paid payload."""
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    session, caster, combat, headers, mover = battle
    ready = build_ready_spell_payload(actor_id='target', actor_name='Ready acid mage',
        target_id=mover.id, target_name=mover.name, spell_name='酸液飞溅', spell_level=0,
        trigger_match='any_movement')
    ready.update(character_level=5, _release_target_ids=target_ids)
    enemy = {'id': 'target', 'name': 'Ready acid mage', 'hp_current': 100, 'level': 17,
        'cantrips': ['Acid Splash'], 'spell_slots': {'1st': 1},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14}, 'conditions': [],
        'concentration': build_ready_spell_concentration_name('酸液飞溅')}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.turn_states = {**(combat.turn_states or {}),
        'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 5, 'y': 6}}
    await db.commit()
    return f'/game/combat/{session.id}', {'entity_id': mover.id, 'to_x': 7, 'to_y': 5,
        'combat_id': combat.id, 'expected_turn_token': f'1:1:{mover.id}', 'request_id': str(uuid4())}


async def test_enemy_ready_acid_second_target_defense_keeps_original_target_and_roll(client,
        db_session, acid_ready, combat_server_dice):
    session, caster, combat, headers, mover = acid_ready
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Enemy Ready second ward', char_class='Wizard', race='Human', level=3, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': 1},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id]}
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 7, 'y': 6}}
    url, movement = await enemy_ready_move(db_session, acid_ready, [mover.id, second.id])
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url + '/move', headers=headers, json=movement)
    assert first.status_code == 200 and first.json().get('pending_movement'), first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == second.id, first.text
    await db_session.refresh(mover)
    await db_session.refresh(second)
    assert mover.hp_current == second.hp_current == 100
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][second.id]['pending_attack_reaction']
    request = {'character_id': second.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json().get('pending_defense'), done.text
    finish = await client.post(url + '/move', headers=headers, json=movement)
    assert finish.status_code == 200 and not finish.json().get('pending_movement'), finish.text
    ready = finish.json()['ready_action_results'][0]
    assert ready['actor_id'] == 'target' and ready['target_id'] == mover.id
    assert ready['target_state']['target_id'] == mover.id and ready['target_new_hp'] == 94
    assert [row['target_id'] for row in ready['target_results']] == [mover.id, second.id]
    assert [row['damage'] for row in ready['target_results']] == [6, 3]
    assert ready['damage'] == 9 and ready['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    assert (await client.post(url + '/move', headers=headers, json=movement)).json() == finish.json()
    for item in (mover, second, session, combat):
        await db_session.refresh(item)
    assert mover.hp_current == 94 and second.hp_current == 97
    assert second.spell_slots['1st'] == 0
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert combat.turn_states['target']['reaction_used']


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_acid_cutting_words_changes_shared_roll_before_both_injuries(client,
        db_session, acid_ready, combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, mover = acid_ready
    bard = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Ready shared roll bard', char_class='Bard', subclass='Lore', race='Human', level=5,
        hp_current=100, ability_scores=deepcopy(caster.ability_scores),
        derived={'hp_max': 100, 'ac': 10, 'speed': 30}, conditions=[], condition_durations={},
        class_resources={'bardic_inspiration_remaining': 2}, equipment={})
    db_session.add(bard)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, bard.id]}
    combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 7, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    if kind == 'character':
        url, movement, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
        first = await client.post(url + '/reaction', headers=headers, json={
            'character_id': caster.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
            'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, bard.id]})
    else:
        url, movement = await enemy_ready_move(db_session, acid_ready, [mover.id, bard.id])
        first = await client.post(url + '/move', headers=headers, json=movement)
    assert first.status_code == 200 and first.json().get('pending_movement'), first.text
    for item in (mover, bard):
        await db_session.refresh(item)
        assert item.hp_current == 100
    snapshot = await client.get(url, headers=headers)
    assert not any(key in snapshot.text for key in ('acid_sequence', 'acid_damage', 'pending_ready_spell_hit'))
    prompt = snapshot.json()['turn_states'][bard.id]['pending_attack_reaction']
    request = {'character_id': bard.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
    combat_server_dice(d20=[20], damage=[2])
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    finish = await client.post(url + '/move', headers=headers, json=movement)
    assert finish.status_code == 200 and not finish.json().get('pending_movement'), finish.text
    ready = finish.json()['ready_action_results'][0]
    assert [row['damage'] for row in ready['target_results']] == [4, 4]
    assert ready['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert ready['dice_detail']['shared_damage_reduction'] == 2
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    for item in (mover, bard):
        await db_session.refresh(item)
        assert item.hp_current == 96
    assert bard.class_resources['bardic_inspiration_remaining'] == 1


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_acid_arrival_wait_precedes_second_target_without_repeating_move(client,
        db_session, acid_ready, combat_turn_intent, combat_server_dice, kind):
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, mover = acid_ready
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Arrival second', char_class='Fighter', race='Human', level=1, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Acid arrival traveler', race='Human', char_class='Fighter', level=13, hp_current=60,
        ability_scores=deepcopy(mover.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add_all([second, passenger])
    mover.concentration = 'Banishment'
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 7, 'y': 6}, passenger.id: {'x': 10, 'y': 5}}
    combat.grid_data = {'10_5': {'type': 'hazard', 'label': 'Arrival fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=mover.id,
        target_ids=[passenger.id], spell_level=4, cast_id='c208-ready-acid-return')
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    if kind == 'character':
        url, movement, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
        first = await client.post(url + '/reaction', headers=headers, json={
            'character_id': caster.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
            'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, second.id]})
    else:
        url, movement = await enemy_ready_move(db_session, acid_ready, [mover.id, second.id])
        first = await client.post(url + '/move', headers=headers, json=movement)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id, first.text
    for item in (mover, second, passenger):
        await db_session.refresh(item)
    assert mover.hp_current == second.hp_current == 94 and passenger.hp_current == 60
    snapshot = await client.get(url, headers=headers)
    assert 'acid_sequence' not in snapshot.text and 'pending_ready_spell_hit' not in snapshot.text
    request = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': first.json()['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    finish = await client.post(url + '/move', headers=headers, json=movement)
    assert finish.status_code == 200 and not finish.json().get('pending_movement'), finish.text
    ready = finish.json()['ready_action_results'][0]
    assert [row['target_id'] for row in ready['target_results']] == [mover.id, second.id]
    assert [row['damage'] for row in ready['target_results']] == [6, 6]
    assert ready['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    assert (await client.post(url + '/move', headers=headers, json=movement)).json() == finish.json()
    for item in (mover, second, passenger, combat):
        await db_session.refresh(item)
    assert mover.hp_current == second.hp_current == 94 and passenger.hp_current == 57
    assert combat.entity_positions[mover.id] == {'x': 7, 'y': 5}
    assert combat.turn_states[mover.id]['movement_used'] == 1


async def test_ready_acid_save_and_concentration_receipts_finish_after_arrival(client,
        db_session, acid_ready, combat_turn_intent, combat_server_dice):
    from services.character_control_service import set_character_control
    from services.combat_banishment_service import begin_banishment
    session, caster, combat, headers, mover = acid_ready
    mover.level = 13
    mover.concentration = 'Banishment'
    mover.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, mover, user_id=caster.user_id)
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Return receipt second', char_class='Fighter', race='Human', level=13, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2},
        concentration='Fly', equipment={})
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Return receipt traveler', char_class='Fighter', race='Human', level=13, hp_current=60,
        ability_scores=deepcopy(mover.ability_scores), derived={'hp_max': 60, 'ac': 15, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'},
        equipment={})
    db_session.add_all([second, passenger])
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id, passenger.id]}
    set_character_control(session, second, user_id=caster.user_id)
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 7, 'y': 6}, passenger.id: {'x': 10, 'y': 5}}
    combat.grid_data = {'10_5': {'type': 'hazard', 'label': 'Receipt arrival fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 20, 'save_ability': 'dex', 'half_on_save': True}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=mover.id,
        target_ids=[passenger.id], spell_level=4, cast_id='c208-ready-acid-receipt-return')
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url, movement, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
    release = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, second.id]}
    first = await client.post(url + '/reaction', headers=headers, json=release)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    current = (await client.get(url, headers=headers)).json()
    dex = {'character_id': mover.id, 'combat_id': combat.id,
        'pending_reaction_id': current['turn_states'][mover.id]['pending_indomitable']['pending_reaction_id'],
        'reaction_type': 'decline'}
    after_dex = await client.post(url + '/reaction', headers=headers, json=dex)
    assert after_dex.status_code == 200 and after_dex.json()['pending_save'], after_dex.text
    current = (await client.get(url, headers=headers)).json()
    second_dex = {'character_id': second.id, 'combat_id': combat.id,
        'pending_reaction_id': current['turn_states'][second.id]['pending_indomitable']['pending_reaction_id'],
        'reaction_type': 'decline'}
    after_dex = await client.post(url + '/reaction', headers=headers, json=second_dex)
    assert after_dex.status_code == 200 and after_dex.json()['pending_concentration'], after_dex.text
    current = (await client.get(url, headers=headers)).json()
    con = {**dex, 'pending_reaction_id': current['turn_states'][mover.id]['pending_indomitable']['pending_reaction_id']}
    after_con = await client.post(url + '/reaction', headers=headers, json=con)
    assert after_con.status_code == 200, after_con.text
    assert after_con.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    for actor in (mover, second, passenger):
        await db_session.refresh(actor)
    assert mover.hp_current == second.hp_current == 94 and passenger.hp_current == 60
    arrival = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': after_con.json()['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
    done = await client.post(url + '/reaction', headers=headers, json=arrival)
    assert done.status_code == 200, done.text
    current = (await client.get(url, headers=headers)).json()
    assert current['reaction_pending']
    second_con = {**second_dex,
        'pending_reaction_id': current['turn_states'][second.id]['pending_indomitable']['pending_reaction_id']}
    done = await client.post(url + '/reaction', headers=headers, json=second_con)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    finish = await client.post(url + '/move', headers=headers, json=movement)
    assert finish.status_code == 200 and not finish.json()['pending_movement'], finish.text
    assert [row['damage'] for row in finish.json()['ready_action_results'][0]['target_results']] == [6, 6]
    for request in (release, dex, second_dex, con, arrival, second_con):
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200, replay.text
        assert not any(replay.json().get(key) for key in ('pending_save', 'pending_defense',
            'pending_concentration', 'pending_after_damage', 'pending_movement', 'reaction_prompt')), replay.json()
        if request in (dex, second_dex, con, second_con):
            final_second = next(row for row in replay.json()['target_results'] if row['target_id'] == second.id)
            assert final_second['concentration'] is None, final_second
    assert (await client.post(url + '/move', headers=headers, json=movement)).json() == finish.json()
    current = (await client.get(url, headers=headers)).json()
    assert not current['reaction_pending']
    for actor in (mover, second, passenger, combat, caster):
        await db_session.refresh(actor)
    assert mover.hp_current == second.hp_current == 94 and passenger.hp_current == 57
    assert mover.concentration is None
    assert second.concentration is None
    assert mover.class_resources['indomitable_remaining'] == passenger.class_resources['indomitable_remaining'] == 2
    assert caster.spell_slots == {'1st': 3}
    assert combat.turn_states[mover.id]['movement_used'] == 1
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
