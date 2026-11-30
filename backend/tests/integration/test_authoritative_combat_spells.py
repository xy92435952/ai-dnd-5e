"""Spell commands persist server outcomes and resume without a second cost."""
import asyncio
from uuid import uuid4

import pytest

from api.auth import create_token
from models import CombatState

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('fault_stage', ['before_commit', 'after_commit'])
async def test_ai_area_spell_two_players_resume_atomically_without_another_decision(client, db_session,
        spell_battle, sample_user, combat_server_dice, monkeypatch, fault_stage):
    from unittest.mock import AsyncMock
    from models import User, Character, SessionMember
    from services import ai_combat_agent, combat_ai_spell_save_decision_service as decisions
    session, hero, combat, headers, _ = spell_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    hero.char_class, hero.level, hero.hp_current = 'Fighter', 9, 50
    hero.class_resources, hero.known_spells = {'indomitable_remaining': 1}, []
    guest = User(id='ai-save-guest', username='ai-save-guest', password_hash='unused')
    defender = Character(id='ai-save-fighter', session_id=session.id, user_id=guest.id, is_player=True,
        name='Guest Fighter', race='Human', char_class='Fighter', level=9, hp_current=50,
        ability_scores=hero.ability_scores, derived={**hero.derived, 'hp_max': 50},
        proficient_saves=['str', 'con'], class_resources={'indomitable_remaining': 1},
        conditions=[], condition_durations={})
    db_session.add_all([guest, defender,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=defender.id, role='player')])
    enemy = {'id': 'target', 'name': 'Enemy Mage', 'hp_current': 100,
        'equipment': {'gear': ['Component Pouch']},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15},
        'known_spells': ['火球术'], 'spell_slots': {'3rd': 1}, 'conditions': ['poisoned'],
        'condition_durations': {'poisoned': 2}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [{'character_id': 'target', 'name': enemy['name'], 'is_enemy': True},
        {'character_id': hero.id, 'is_player': True}, {'character_id': defender.id, 'is_player': True}]
    combat.entity_positions = {'target': {'x': 1, 'y': 1}, hero.id: {'x': 6, 'y': 5}, defender.id: {'x': 6, 'y': 6}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火球术',
        'target_id': hero.id, 'reason': 'saved area cast', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[2, 2, 20], damage=[3])
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    pending = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    # Roster order may choose either player first; resolve the actual saved owner.
    await db_session.refresh(combat)
    first_id = next(key for key, ts in combat.turn_states.items() if ts.get('pending_indomitable'))
    second_id = defender.id if first_id == hero.id else hero.id
    owners = {hero.id: headers, defender.id: guest_headers}
    prompt = combat.turn_states[first_id]['pending_indomitable']
    first = await client.post(url + '/reaction', headers=owners[first_id], json={
        'character_id': first_id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert first.status_code == 200 and first.json()['pending_save'] and first.json()['reaction_prompt'] is None, first.text
    snapshot = (await client.get(url, headers=owners[second_id])).json()
    assert 'ai_spell_continuation' not in snapshot['turn_states']['target']
    other_snapshot = (await client.get(url, headers=owners[first_id])).json()
    assert 'pending_indomitable' not in other_snapshot['turn_states'][second_id]
    prompt = snapshot['turn_states'][second_id]['pending_indomitable']
    answer = {'character_id': second_id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url + '/reaction', headers=owners[first_id], json=answer)).status_code == 403
    real_commit = decisions.commit_revisioned

    async def fail_commit(db, session, **kwargs):
        if fault_stage == 'after_commit':
            await real_commit(db, session, **kwargs)
        raise RuntimeError('injected AI save failure')

    monkeypatch.setattr(decisions, 'commit_revisioned', fail_commit)
    with pytest.raises(RuntimeError, match='injected AI save failure'):
        await client.post(url + '/reaction', headers=owners[second_id], json=answer)
    monkeypatch.setattr(decisions, 'commit_revisioned', real_commit)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    if fault_stage == 'before_commit':
        assert combat.current_turn_index == 0
        assert session.game_state['enemies'][0]['condition_durations']['poisoned'] == 2
        for character in [hero, defender]:
            await db_session.refresh(character)
            assert character.hp_current == 50 and character.class_resources['indomitable_remaining'] == 1
    final = await client.post(url + '/reaction', headers=owners[second_id], json=answer)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert (await client.post(url + '/reaction', headers=owners[second_id], json=answer)).json() == final.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    for character in [hero, defender]:
        await db_session.refresh(character)
        assert character.hp_current == (26 if character.id == first_id else 38)
        assert character.class_resources['indomitable_remaining'] == (1 if character.id == first_id else 0)
    assert combat.current_turn_index == 1 and combat.round_number == 1
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    assert session.game_state['enemies'][0]['condition_durations']['poisoned'] == 1
    assert decision.await_count == 1


@pytest.mark.parametrize('choice', ['decline', 'indomitable'])
@pytest.mark.parametrize('kind', ['damage', 'control', 'damage_unconscious'])
@pytest.mark.parametrize('counterspell', [False, True])
async def test_ai_spell_waits_for_human_save_then_finishes_original_turn(client, db_session,
        spell_battle, combat_server_dice, combat_reaction_intent, monkeypatch, choice, kind, counterspell):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from services.dnd_rules import calc_derived
    session, hero, combat, headers, _ = spell_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Eldritch Knight', 13
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores, subclass=hero.subclass)
    original_hp = 10 if kind == 'damage_unconscious' else 50
    hero.hp_current = original_hp
    hero.class_resources = {'indomitable_remaining': 1}
    hero.known_spells = ['Counterspell'] if counterspell else []
    hero.spell_slots = {'3rd': 1}
    spell_name, slot = ('火球术', '3rd') if kind != 'control' else ('失明/耳聋', '2nd')
    enemy = {'id': 'target', 'name': 'Enemy Mage', 'hp_current': 100,
        'equipment': {'gear': ['Component Pouch']},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15, 'spell_ability': 'int', 'ability_modifiers': {'int': 4}},
        'known_spells': [spell_name], 'spell_slots': {slot: 1}, 'conditions': ['poisoned'],
        'condition_durations': {'poisoned': 2}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [{'character_id': 'target', 'name': enemy['name'], 'is_enemy': True},
        {'character_id': hero.id, 'name': hero.name, 'is_player': True}]
    combat.entity_positions = {'target': {'x': 1, 'y': 1}, hero.id: {'x': 6, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': spell_name,
        'target_id': hero.id, 'reason': 'saved cast', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[2, 20], damage=[3])
    url = f'/game/combat/{session.id}'
    request = {'expected_turn_token': '1:0:target'}
    pending = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert pending.status_code == 200, pending.text
    if counterspell:
        assert pending.json()['reaction_prompt']['trigger'] == 'spell_cast'
        declined = await client.post(url + '/reaction', headers=headers,
            json=await combat_reaction_intent(session.id, {'character_id': hero.id, 'reaction_type': 'decline'}))
        assert declined.status_code == 200, declined.text
        pending = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    assert pending.json()['next_turn_index'] == 0
    assert decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.hp_current == original_hp and not hero.conditions
    assert session.game_state['enemies'][0]['spell_slots'][slot] == 0
    assert session.game_state['enemies'][0]['condition_durations']['poisoned'] == 2
    replay_wait = await client.post(url + '/ai-turn', headers=headers, json=request)
    if counterspell:
        # The durable counter chain keeps the original AI command receipt while
        # its target is deciding a save; retrying must not ask the AI again.
        assert replay_wait.status_code == 200 and replay_wait.json() == pending.json()
    else:
        assert replay_wait.status_code == 409
    assert decision.await_count == 1
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][hero.id]['pending_indomitable']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id']}
    first, replay = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert first.status_code == replay.status_code == 200, (first.text, replay.text)
    assert first.json() == replay.json() and not first.json()['pending_save']
    await db_session.refresh(session)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and combat.round_number == 1
    assert not combat.turn_states['target'].get('ai_spell_continuation')
    assert not combat.turn_states[hero.id].get('pending_indomitable')
    assert session.game_state['enemies'][0]['spell_slots'][slot] == 0
    assert session.game_state['enemies'][0]['condition_durations']['poisoned'] == 1
    assert hero.class_resources['indomitable_remaining'] == (0 if choice == 'indomitable' else 1)
    assert hero.spell_slots['3rd'] == 1
    if kind != 'control':
        assert hero.hp_current == max(0, original_hp - (12 if choice == 'indomitable' else 24))
        assert first.json()['spell_result']['target_results'][0]['save']['d20'] == (20 if choice == 'indomitable' else 2)
        if kind == 'damage_unconscious':
            assert not first.json()['combat_over'] and session.combat_active
            assert 'unconscious' in hero.conditions
            snapshot = (await client.get(url, headers=headers)).json()
            assert snapshot['turn_states'][hero.id]['turn_start_hp'] == 0
            assert snapshot['turn_states'][hero.id]['turn_start_life_state'] == 'dying'
    else:
        assert ('blinded' in hero.conditions) == (choice == 'decline')
    replay_done = await client.post(url + '/ai-turn', headers=headers, json=request)
    if counterspell:
        assert replay_done.status_code == 200 and not replay_done.json().get('pending_save')
        assert replay_done.json()['next_turn_index'] == 1
        assert replay_done.json()['damage'] == first.json()['damage']
        assert (await client.post(url + '/ai-turn', headers=headers, json=request)).json() == replay_done.json()
    else:
        assert replay_done.status_code == 409
    assert decision.await_count == 1


@pytest.mark.parametrize('fault_stage', ['before_commit', 'after_commit'])
async def test_two_human_spell_saves_resume_across_transaction_failure(client, db_session, spell_battle,
        sample_user, combat_server_dice, monkeypatch, fault_stage):
    from models import Character, User, SessionMember
    from services import combat_spell_save_decision_service as decisions
    session, caster, combat, headers, body = spell_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'))
    defenders, guest_headers = [], []
    for index in range(2):
        guest = User(id=f'save-owner-{index}', username=f'save-owner-{index}', password_hash='unused')
        defender = Character(id=f'save-fighter-{index}', session_id=session.id, user_id=guest.id, is_player=True,
            name=f'Fighter {index}', race='Human', char_class='Fighter', level=9, hp_current=50,
            ability_scores=caster.ability_scores, derived={**caster.derived, 'hp_max': 50},
            proficient_saves=['str', 'con'], class_resources={'indomitable_remaining': 1},
            conditions=[], condition_durations={})
        db_session.add_all([guest, defender, SessionMember(session_id=session.id, user_id=guest.id,
            character_id=defender.id, role='player')])
        defenders.append(defender)
        guest_headers.append({'Authorization': f'Bearer {create_token(guest.id, guest.username)}'})
    caster.level, caster.spell_slots = 5, {'3rd': 2}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 1}, 'target': {'x': 12, 'y': 12},
        defenders[0].id: {'x': 6, 'y': 5}, defenders[1].id: {'x': 6, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[2, 2, 20], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json={**body,
        'spell_name': '火球术', 'spell_level': 3, 'aoe_center': '6_5', 'target_ids': [d.id for d in defenders]})
    assert prepared.status_code == 200, prepared.text
    confirmation = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    snapshot = (await client.get(url, headers=guest_headers[0])).json()
    prompt = snapshot['turn_states'][defenders[0].id]['pending_indomitable']
    first = await client.post(url + '/reaction', headers=guest_headers[0], json={
        'character_id': defenders[0].id, 'reaction_type': 'decline', 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    for defender in defenders:
        await db_session.refresh(defender)
        assert defender.hp_current == 50
    snapshot = (await client.get(url, headers=guest_headers[1])).json()
    prompt = snapshot['turn_states'][defenders[1].id]['pending_indomitable']
    answer = {'character_id': defenders[1].id, 'reaction_type': 'indomitable', 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    real_commit = decisions.commit_revisioned

    async def fail_commit(db, session, **kwargs):
        if fault_stage == 'after_commit':
            await real_commit(db, session, **kwargs)
        else:
            await db.rollback()
        raise RuntimeError('injected spell save failure')

    monkeypatch.setattr(decisions, 'commit_revisioned', fail_commit)
    with pytest.raises(RuntimeError, match='injected spell save failure'):
        await client.post(url + '/reaction', headers=guest_headers[1], json=answer)
    monkeypatch.setattr(decisions, 'commit_revisioned', real_commit)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    for defender in defenders:
        await db_session.refresh(defender)
    assert caster.spell_slots['3rd'] == 1
    if fault_stage == 'before_commit':
        assert [d.hp_current for d in defenders] == [50, 50]
        assert defenders[1].class_resources['indomitable_remaining'] == 1
        assert combat.turn_states[defenders[1].id]['pending_indomitable']['pending_reaction_id'] == answer['pending_reaction_id']
        assert combat.turn_states[caster.id]['pending_spell']['save_resolution']['phase']['results'][defenders[0].id]['d20'] == 2
    final = await client.post(url + '/reaction', headers=guest_headers[1], json=answer)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert (await client.post(url + '/reaction', headers=guest_headers[1], json=answer)).json() == final.json()
    original = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert original.status_code == 200 and not original.json()['pending_save'], original.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    for defender in defenders:
        await db_session.refresh(defender)
    assert caster.spell_slots['3rd'] == 1
    assert [d.hp_current for d in defenders] == [26, 38]
    assert [d.class_resources['indomitable_remaining'] for d in defenders] == [1, 0]
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert all(not combat.turn_states[d.id].get('pending_indomitable') for d in defenders)


@pytest.mark.parametrize('choice', ['decline', 'indomitable'])
@pytest.mark.parametrize('kind', ['damage', 'control', 'damage_quickened', 'damage_direct'])
@pytest.mark.parametrize('bardic', [False, True])
async def test_human_spell_indomitable_waits_and_resumes_with_separate_owner_receipts(client, db_session,
        spell_battle, sample_user, combat_server_dice, combat_turn_intent, choice, kind, bardic):
    from models import Character, User, SessionMember
    session, caster, combat, headers, body = spell_battle
    damage_spell = kind != 'control'
    guest = User(id='save-guest', username='save-guest', password_hash='unused')
    defender = Character(id='save-defender', session_id=session.id, user_id=guest.id, is_player=True,
        name='Defender', race='Human', char_class='Fighter', level=9, hp_current=50,
        ability_scores=caster.ability_scores, derived={**caster.derived, 'hp_max': 50},
        proficient_saves=['str', 'con'],
        class_resources={'indomitable_remaining': 1}, conditions=[], condition_durations={})
    if bardic:
        defender.class_resources = {**defender.class_resources, 'bardic_inspiration': {
            'die': 'd8', 'uses_remaining': 1, 'source_character_id': 'bard'}}
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([guest, defender,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=defender.id, role='player')])
    caster.level, caster.spell_slots = 5, {'2nd': 2, '3rd': 2}
    from services.dnd_rules import calc_derived
    if kind == 'damage_quickened':
        caster.char_class = 'Sorcerer'
        caster.class_resources = {'sorcery_points': 3}
    caster.ability_scores = {**caster.ability_scores, 'int': 18, 'cha': 18}
    caster.derived = calc_derived(caster.char_class, 5, caster.ability_scores)
    combat.entity_positions = {caster.id: {'x': 1, 'y': 1}, defender.id: {'x': 6, 'y': 5},
        'target': {'x': 12, 'y': 12}}
    await db_session.commit()
    combat_server_dice(d20=[2, 20], damage=[3])
    url = f'/game/combat/{session.id}'
    body = {**body, 'target_ids': [defender.id], 'spell_name': '火球术' if damage_spell else '失明/耳聋',
        'spell_level': 3 if damage_spell else 2}
    if damage_spell:
        body['aoe_center'] = '6_5'
    if kind == 'damage_quickened':
        body['metamagic'] = 'quickened'
    if kind == 'damage_direct':
        confirm_url, confirm_payload = url + '/spell', body
        waiting = await client.post(confirm_url, headers=headers, json=confirm_payload)
        assert waiting.status_code == 200, waiting.text
        confirmation = {'pending_spell_id': waiting.json()['pending_spell_id']}
    else:
        prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        confirmation = {'pending_spell_id': prepared.json()['pending_spell_id']}
        confirm_url, confirm_payload = url + '/spell-confirm', confirmation
        waiting = await client.post(confirm_url, headers=headers, json=confirm_payload)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['action'] == 'reaction_prompt' and waiting.json()['reaction_prompt'] is None
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    bardic_answer = {'character_id': defender.id, 'target_id': defender.id, 'reaction_type': 'bardic_spell_save',
        'pending_spell_id': confirmation['pending_spell_id']}
    if bardic:
        waiting = await client.post(url + '/reaction', headers=guest_headers, json=bardic_answer)
        assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_save']
    caster_waiting = await client.post(confirm_url, headers=headers, json=confirm_payload)
    assert caster_waiting.status_code == 200 and caster_waiting.json()['pending_save'], caster_waiting.text
    await db_session.refresh(defender)
    await db_session.refresh(caster)
    assert defender.hp_current == 50 and defender.conditions == []
    slot = '3rd' if damage_spell else '2nd'
    assert caster.spell_slots[slot] == 1
    if kind == 'damage_quickened':
        assert caster.class_resources['sorcery_points'] == 1
    assert (await client.post(confirm_url, headers=headers, json=confirm_payload)).json() == caster_waiting.json()
    blocked = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert blocked.status_code == 409
    snapshot = (await client.get(url, headers=guest_headers)).json()
    prompt = snapshot['turn_states'][defender.id]['pending_indomitable']
    answer = {'character_id': defender.id, 'reaction_type': choice, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    forbidden = await client.post(url + '/reaction', headers=headers, json=answer)
    assert forbidden.status_code == 403, forbidden.text
    resolved, replay = await asyncio.gather(*(client.post(url + '/reaction', headers=guest_headers, json=answer) for _ in range(2)))
    assert resolved.status_code == replay.status_code == 200, (resolved.text, replay.text)
    assert resolved.json() == replay.json() and not resolved.json()['pending_save']
    assert 'remaining_slots' not in resolved.json() and 'turn_state' not in resolved.json()
    assert resolved.json()['class_resources']['indomitable_remaining'] == (0 if choice == 'indomitable' else 1)
    await db_session.refresh(defender)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots[slot] == 1
    assert not combat.turn_states[defender.id].get('pending_indomitable')
    assert not combat.turn_states[caster.id].get('pending_spell')
    if damage_spell:
        assert defender.hp_current == (38 if choice == 'indomitable' else 26)
    else:
        assert ('blinded' in defender.conditions) == (choice == 'decline')
    final = await client.post(confirm_url, headers=headers, json=confirm_payload)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert final.json()['remaining_slots'][slot] == 1
    assert (await client.post(confirm_url, headers=guest_headers, json=confirm_payload)).status_code == 403
    if kind == 'damage_quickened':
        assert caster.class_resources['sorcery_points'] == 1
        assert combat.turn_states[caster.id]['bonus_action_used']
        assert not combat.turn_states[caster.id]['action_used']
    if bardic:
        bardic_replay = await client.post(url + '/reaction', headers=guest_headers, json=bardic_answer)
        assert bardic_replay.status_code == 200 and not bardic_replay.json()['pending_save'], bardic_replay.text
        assert defender.class_resources['bardic_inspiration']['uses_remaining'] == 0


async def test_eldritch_knight_saves_against_own_area_spell_and_replays_after_combat_ends(client,
        db_session, spell_battle, combat_server_dice):
    from sqlalchemy import select
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Fighter', 'Eldritch Knight', 13
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Fighter', 13, caster.ability_scores, subclass='Eldritch Knight')
    caster.hp_current = 50
    caster.class_resources = {'indomitable_remaining': 2}
    caster.known_spells = ['火球术']
    caster.spell_slots = {'3rd': 1}
    session.game_state = {**session.game_state, 'enemies': [{
        'id': 'target', 'name': 'Enemy', 'hp_current': 1, 'derived': {'hp_max': 1, 'ac': 10}}]}
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json={**body,
        'spell_name': '火球术', 'spell_level': 3, 'aoe_center': '6_5', 'target_ids': [caster.id, 'target']})
    assert prepared.status_code == 200, prepared.text
    confirmation = {'pending_spell_id': prepared.json()['pending_spell_id']}
    pending = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert pending.status_code == 200 and pending.json()['pending_save'], pending.text
    prompt = pending.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == caster.id
    await db_session.refresh(caster)
    assert caster.spell_slots['3rd'] == 0 and caster.hp_current == 50
    combat_server_dice(d20=[20], damage=[3])
    answer = {'character_id': caster.id, 'reaction_type': 'indomitable', 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    first = await client.post(url + '/reaction', headers=headers, json=answer)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    assert first.json()['outcome'] == 'victory'
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == first.json()
    assert await db_session.scalar(select(CombatState).where(CombatState.id == combat.id)) is None
    final = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert final.status_code == 200 and final.json()['combat_over'], final.text
    await db_session.refresh(caster)
    assert caster.spell_slots['3rd'] == 0 and caster.class_resources['indomitable_remaining'] == 1
    assert caster.hp_current == 38


@pytest.mark.parametrize('endpoint', ['spell', 'spell-confirm'])
@pytest.mark.parametrize('kind', ['damage', 'control'])
async def test_enemy_indomitable_spell_save_persists_and_does_not_repeat(client, db_session, spell_battle,
        combat_server_dice, endpoint, kind):
    from copy import deepcopy
    session, caster, combat, headers, body = spell_battle
    state = deepcopy(session.game_state)
    state['enemies'][0].update(char_class='Fighter', level=9, conditions=[],
        class_resources={'indomitable_remaining': 1})
    session.game_state = state
    caster.level = 5
    caster.spell_slots = {'2nd': 2, '3rd': 2}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 1}, 'target': {'x': 6, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[2, 20], damage=[3])
    body = {**body, 'spell_name': '火球术' if kind == 'damage' else '失明/耳聋',
        'spell_level': 3 if kind == 'damage' else 2}
    if kind == 'damage':
        body['aoe_center'] = '6_5'
    url = f'/game/combat/{session.id}'
    if endpoint == 'spell-confirm':
        prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        body = {'pending_spell_id': prepared.json()['pending_spell_id']}
    responses = await asyncio.gather(*(client.post(url + '/' + endpoint, headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    target_state = result['aoe_results'][0] if kind == 'damage' else result['target_state']
    assert target_state['save']['indomitable']['original_d20'] == 2
    assert target_state['save']['d20'] == 20 and target_state['save']['success']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    enemy = session.game_state['enemies'][0]
    assert enemy['class_resources']['indomitable_remaining'] == 0
    assert 'blinded' not in enemy['conditions']
    assert caster.spell_slots['3rd' if kind == 'damage' else '2nd'] == 1
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['combat_id'] == combat.id


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_sleep_server_area_hp_pool_and_retry_persist(client, db_session, spell_battle, sample_user, monkeypatch, multiplayer):
    from models import SessionMember
    from services import dnd_rules
    session, caster, combat, headers, body = spell_battle
    if multiplayer:
        session.is_multiplayer = True
        session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=caster.id,role='host'))
    caster.hp_current = 7
    caster.race = 'Human'
    session.game_state = {**session.game_state, 'enemies':[{'id':'target','name':'Goblin','hp_current':3,'derived':{'hp_max':3}}]}
    await db_session.commit()
    monkeypatch.setattr(dnd_rules,'roll_dice',lambda notation: {'total':10,'notation':notation,'rolls':[2]*5})
    url=f'/game/combat/{session.id}'
    prepared=await client.post(url+'/spell-roll',headers=headers,json={**body,'spell_name':'睡眠','aoe_center':'6_5'})
    assert prepared.status_code==200,prepared.text
    assert {t['id'] for t in prepared.json()['targets']} == {caster.id,'target'}
    confirmed=await client.post(url+'/spell-confirm',headers=headers,json={'pending_spell_id':prepared.json()['pending_spell_id']})
    assert confirmed.status_code==200,confirmed.text
    assert confirmed.json()['dice_detail']['sleep_pool']==10
    retry=await client.post(url+'/spell-confirm',headers=headers,json={'pending_spell_id':prepared.json()['pending_spell_id']})
    assert retry.json()==confirmed.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.hp_current==7 and caster.spell_slots['1st']==2 and 'unconscious' in caster.conditions
    assert 'unconscious' in session.game_state['enemies'][0]['conditions']
    assert (await client.get(url,headers=headers)).status_code==200


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_teleport_destination_cost_and_replay(client, db_session, spell_battle, sample_user, multiplayer):
    from models import SessionMember
    session,caster,combat,headers,body=spell_battle
    if multiplayer:
        session.is_multiplayer=True
        session.host_user_id=sample_user.id
        db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=caster.id,role='host'))
    caster.spell_slots={'2nd':2}
    caster.concentration='祝福'
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    intent={**body,'spell_name':'冥界步伐','spell_level':2,'destination':'10_5'}
    result=await client.post(url+'/spell',headers=headers,json=intent)
    assert result.status_code==200,result.text
    retry=await client.post(url+'/spell',headers=headers,json=intent)
    assert retry.json()==result.json()
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert combat.entity_positions[caster.id]=={'x':10,'y':5}
    turn=combat.turn_states[caster.id]
    assert turn['bonus_action_used'] and turn['bonus_spell_cast'] and not turn['action_used'] and turn['movement_used']==0
    assert caster.spell_slots=={'2nd':1} and caster.concentration=='祝福'


async def test_pending_teleport_with_new_occupied_destination_cancels_without_cost(client, db_session, spell_battle):
    session,caster,combat,headers,body=spell_battle
    caster.spell_slots={'2nd':2}
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    prepared=await client.post(url+'/spell-roll',headers=headers,json={**body,'spell_name':'冥界步伐','spell_level':2,'destination':'10_5'})
    assert prepared.status_code==200,prepared.text
    combat.entity_positions={**combat.entity_positions,'target':{'x':10,'y':5}}
    await db_session.commit()
    result=await client.post(url+'/spell-confirm',headers=headers,json={'pending_spell_id':prepared.json()['pending_spell_id']})
    assert result.status_code==200 and result.json()['cancelled'],result.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots=={'2nd':2} and not combat.turn_states[caster.id].get('pending_spell')


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('kind', ['stabilize', 'wake'])
async def test_spell_rescue_and_wake_action_persist_and_replay(client, db_session, spell_battle, sample_user, multiplayer, kind):
    from models import Character, SessionMember
    session,caster,combat,headers,body=spell_battle
    ally=Character(id=str(uuid4()),session_id=session.id,is_player=False,name='Ally',race='Human',char_class='Fighter',
        level=1,ability_scores=caster.ability_scores,derived=caster.derived,hp_current=0 if kind=='stabilize' else 7,
        conditions=['unconscious','prone'],death_saves={'failures':2,'successes':1},
        condition_durations={} if kind=='stabilize' else {'unconscious':10,'magical_sleep':{'source_id':'enemy'}})
    db_session.add(ally)
    session.game_state={**session.game_state,'companion_ids':[ally.id]}
    combat.entity_positions={**combat.entity_positions,ally.id:{'x':5,'y':6}}
    if multiplayer:
        session.is_multiplayer=True
        session.host_user_id=sample_user.id
        db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=caster.id,role='host'))
    await db_session.commit()
    url=f'/game/combat/{session.id}/'+('spell' if kind=='stabilize' else 'action')
    intent={**body,'spell_name':'救死扶伤','spell_level':0,'target_ids':[ally.id]} if kind=='stabilize' else {
        'request_id':str(uuid4()),'entity_id':caster.id,'target_id':ally.id,'action_text':'协助',
        'combat_id':combat.id,'expected_turn_token':body['expected_turn_token']}
    result=await client.post(url,headers=headers,json=intent)
    assert result.status_code==200,result.text
    retry=await client.post(url,headers=headers,json=intent)
    assert retry.status_code==200 and retry.json()==result.json(),retry.text
    await db_session.refresh(ally)
    await db_session.refresh(caster)
    if kind=='stabilize':
        assert ally.hp_current==0 and ally.death_saves['stable'] and 'unconscious' in ally.conditions
    else:
        assert ally.hp_current==7 and 'unconscious' not in ally.conditions and 'prone' in ally.conditions
    assert caster.spell_slots=={'1st':3}


@pytest.mark.parametrize('multiplayer', [False, True])
@pytest.mark.parametrize('route', ['spell-roll', 'spell'])
async def test_narrative_only_spell_rejected_without_resource_or_turn_cost(client, db_session,
        spell_battle, sample_user, multiplayer, route):
    from models import SessionMember
    session, caster, combat, headers, body = spell_battle
    if multiplayer:
        session.is_multiplayer = True
        session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id,
            character_id=caster.id, role='host'))
    caster.cantrips = ['法师之手']
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/{route}', headers=headers,
        json={**body, 'spell_name': '法师之手', 'spell_level': 0})
    assert response.status_code == 400, response.text
    assert '未消耗' in response.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 3}
    turn = (combat.turn_states or {}).get(caster.id, {})
    assert not turn.get('action_used') and not turn.get('pending_spell')


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_legacy_unsupported_pending_spell_cancels_once_and_unlocks_turn(client, db_session,
        spell_battle, sample_user, multiplayer, monkeypatch):
    from models import SessionMember
    from unittest.mock import AsyncMock
    from api.combat import spell_rolls
    session, caster, combat, headers, body = spell_battle
    if multiplayer:
        session.is_multiplayer = True
        session.host_user_id = sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id,
            character_id=caster.id, role='host'))
    narration = AsyncMock(side_effect=AssertionError('cancelled spell must not ask for success narration'))
    monkeypatch.setattr(spell_rolls, 'narrate_action', narration)
    combat.turn_states = {caster.id: {'action_used': False, 'pending_spell': {
        'pending_spell_id': 'legacy-no-effect', 'spell_name': '法师之手', 'spell_level': 0,
        'caster_id': caster.id, 'target_ids': ['target'], 'is_cantrip': True, 'is_aoe': False,
        'spell_type': 'utility', 'combat_id': combat.id, 'turn_token': body['expected_turn_token']}}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell-confirm', headers=headers, json={'pending_spell_id': 'legacy-no-effect'})
    assert first.status_code == 200, first.text
    assert first.json()['cancelled'] and '已取消' in first.json()['narration']
    second = await client.post(url+'/spell-confirm', headers=headers, json={'pending_spell_id': 'legacy-no-effect'})
    assert second.json() == first.json()
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not combat.turn_states[caster.id].get('action_used')
    assert caster.spell_slots == {'1st': 3}
    restored = await client.get(url, headers=headers)
    assert not restored.json()['turn_states'][caster.id].get('pending_spell')
    narration.assert_not_awaited()


async def test_spell_catalog_and_creation_options_expose_support(client):
    spells = (await client.get('/game/spells')).json()
    options = (await client.get('/characters/options')).json()
    spell = next(s for s in spells if s['name_en'] == 'Mage Hand')
    assert spell['support']['status'] == 'narrative'
    assert options['rules_support']['spells'][spell['name']] == spell['support']
    assert 'Druid' in options['rules_support']['classes']
    assert spell['identity']['spell_id'] == '5e_2014:spell:mage-hand'
    assert spell['identity']['books'] == ['PHB2014']
    assert spell['identity']['verification'] == 'official_legacy_wizard_index_only'
    laughter = next(s for s in spells if s['name_en'] == 'Hideous Laughter')
    assert laughter['identity']['spell_id'] == '5e_2014:spell:hideous-laughter'
    assert laughter['support']['status'] == 'simplified'
    assert options['rules_support']['spells'][laughter['name']] == laughter['support']
    class_spells = (await client.get('/game/spells/class/Wizard?max_level=0')).json()
    assert next(s for s in class_spells if s['name_en'] == 'Mage Hand')['identity'] == spell['identity']


@pytest.fixture
async def spell_battle(db_session, sample_session, sample_character, sample_user, combat_server_dice):
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "enemies": [{
        "id": "target", "name": "Target", "hp_current": 100, "derived": {"hp_max": 100, "ac": 10}}]}
    sample_character.char_class = "Wizard"
    sample_character.equipment = {'gear': ['Component Pouch']}
    sample_character.spell_slots = {"1st": 3}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
        turn_order=[{"character_id": sample_character.id, "is_player": True}, {"character_id": "target", "is_enemy": True}],
        entity_positions={sample_character.id: {"x": 5, "y": 5}, "target": {"x": 6, "y": 5}}, turn_states={})
    db_session.add(combat)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"caster_id": sample_character.id, "target_ids": ["target"], "spell_name": "魔法飞弹", "spell_level": 1,
        "combat_id": combat.id, "expected_turn_token": f"1:0:{sample_character.id}", "request_id": str(uuid4())}
    return sample_session, sample_character, combat, headers, body


async def test_prepare_confirm_concurrent_retry_costs_once(client, db_session, spell_battle):
    session, caster, combat, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    a, b = await asyncio.gather(*(client.post(url + "/spell-roll", headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {"1st": 3}
    assert session.game_state["enemies"][0]["hp_current"] == 100
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()["turn_states"][caster.id]["pending_spell"]["combat_id"] == combat.id
    payload = {"pending_spell_id": a.json()["pending_spell_id"]}
    c, d = await asyncio.gather(*(client.post(url + "/spell-confirm", headers=headers, json=payload) for _ in range(2)))
    assert c.status_code == d.status_code == 200, (c.text, d.text)
    assert c.json() == d.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {"1st": 2}
    assert session.game_state["enemies"][0]["hp_current"] == 100 - c.json()["damage"]
    assert session.combat_revision == 2


async def test_pending_spell_blocks_overwrite_and_turn_advance(combat_turn_intent, client, spell_battle):
    session, _, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert first.status_code == 200, first.text
    for route, payload in [("spell-roll", {**body, "request_id": str(uuid4())}), ("end-turn", await combat_turn_intent(session.id)),
                           ("ai-turn", {}), ("action", {"action_text": "dodge"}),
                           ("move", {"entity_id": body["caster_id"], "to_x": 4, "to_y": 5})]:
        response = await client.post(url + "/" + route, headers=headers, json=payload)
        assert response.status_code == 409, (route, response.text)
    narrative = await client.post("/game/action", headers=headers, json={"session_id": session.id, "action_text": "attack"})
    assert narrative.status_code == 409


@pytest.mark.parametrize("field", ["d20_value", "second_d20_value"])
async def test_spell_rejects_client_dice(client, spell_battle, field):
    session, _, _, headers, body = spell_battle
    result = await client.post(f"/game/combat/{session.id}/spell-roll", headers=headers, json={**body, field: 20})
    assert result.status_code == 422


async def test_spell_confirmation_rejects_client_damage_and_stale_battle(client, spell_battle):
    session, _, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    stale = await client.post(url + "/spell-roll", headers=headers, json={**body, "combat_id": "previous"})
    assert stale.status_code == 409
    prepared = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    forged = await client.post(url + "/spell-confirm", headers=headers,
        json={"pending_spell_id": prepared.json()["pending_spell_id"], "damage_values": [99]})
    assert forged.status_code == 422


async def test_direct_spell_reuses_both_receipts(client, db_session, spell_battle):
    session, caster, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}/spell"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200 and retry.json() == first.json()
    await db_session.refresh(caster)
    assert caster.spell_slots == {"1st": 2}


async def test_winning_spell_receipt_survives_combat_cleanup(client, db_session, spell_battle):
    session, caster, _, headers, body = spell_battle
    session.game_state = {**session.game_state, "enemies": [{
        "id": "target", "name": "Target", "hp_current": 1, "derived": {"hp_max": 1, "ac": 10}}]}
    await db_session.commit()
    url = f"/game/combat/{session.id}"
    prepared = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    payload = {"pending_spell_id": prepared.json()["pending_spell_id"]}
    result = await client.post(url + "/spell-confirm", headers=headers, json=payload)
    assert result.status_code == 200 and result.json()["combat_over"], result.text
    replay = await client.post(url + "/spell-confirm", headers=headers, json=payload)
    assert replay.status_code == 200 and replay.json() == result.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {"1st": 2} and not session.combat_active


async def test_spell_receipts_cannot_be_reused_for_a_different_intent(client, spell_battle):
    session, _, _, headers, body = spell_battle
    url = f"/game/combat/{session.id}"
    prepared = await client.post(url + "/spell-roll", headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    changed = await client.post(url + "/spell-roll", headers=headers, json={**body, "spell_level": 2})
    assert changed.status_code == 409
    payload = {"pending_spell_id": prepared.json()["pending_spell_id"]}
    confirmed = await client.post(url + "/spell-confirm", headers=headers, json=payload)
    assert confirmed.status_code == 200, confirmed.text
    changed = await client.post(url + "/spell-confirm", headers=headers,
        json={**payload, "use_bardic_inspiration": True, "bardic_target_id": body["caster_id"]})
    assert changed.status_code == 409


@pytest.mark.parametrize('multiplayer',[False,True])
@pytest.mark.parametrize('option',['quickened','extended'])
async def test_metamagic_http_pending_recovery_and_once_cost(client,db_session,spell_battle,sample_user,multiplayer,option):
    from models import SessionMember
    session,caster,combat,headers,body=spell_battle
    caster.char_class='Sorcerer';caster.level=3;caster.class_resources={'sorcery_points':3}
    caster.known_spells=['魔法飞弹','网'];caster.spell_slots={'1st':3,'2nd':2}
    if multiplayer:
        session.is_multiplayer=True;session.host_user_id=sample_user.id
        db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=caster.id,role='host'))
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    payload={**body,'metamagic':option}
    if option=='extended':payload.update(spell_name='网',spell_level=2,aoe_center='6_5')
    proposal=await client.post(url+'/spell-roll',headers=headers,json=payload)
    assert proposal.status_code==200,proposal.text
    await db_session.refresh(caster)
    assert caster.class_resources['sorcery_points']==3
    snapshot=await client.get(url,headers=headers)
    pending=snapshot.json()['turn_states'][caster.id]['pending_spell']
    assert pending['metamagic']==option
    confirmation={'pending_spell_id':pending['pending_spell_id']}
    result=await client.post(url+'/spell-confirm',headers=headers,json=confirmation)
    assert result.status_code==200,result.text
    repeat=await client.post(url+'/spell-confirm',headers=headers,json=confirmation)
    assert repeat.json()==result.json()
    await db_session.refresh(caster);await db_session.refresh(combat)
    assert caster.class_resources['sorcery_points']==(1 if option=='quickened' else 2)
    if option=='quickened':
        assert combat.turn_states[caster.id]['bonus_action_used']
        assert not combat.turn_states[caster.id]['action_used']


@pytest.mark.parametrize('multiplayer',[False,True])
async def test_wild_shape_choice_attack_refresh_and_replay(client,db_session,spell_battle,sample_user,multiplayer):
    from models import SessionMember
    from services.dnd_rules import calc_derived
    session,caster,combat,headers,body=spell_battle
    caster.char_class='Druid';caster.level=2;caster.subclass='Circle of the Moon'
    caster.derived=calc_derived('Druid',2,caster.ability_scores,subclass=caster.subclass)
    caster.class_resources={'wild_shape_remaining':2}
    if multiplayer:
        session.is_multiplayer=True;session.host_user_id=sample_user.id
        db_session.add(SessionMember(session_id=session.id,user_id=sample_user.id,character_id=caster.id,role='host'))
    await db_session.commit()
    url=f'/game/combat/{session.id}'
    payload={'feature_name':'wild_shape','form_name':'Bear','request_id':str(uuid4()),'combat_id':combat.id,
        'entity_id':caster.id,'expected_turn_token':body['expected_turn_token']}
    result=await client.post(url+'/class-feature',headers=headers,json=payload)
    assert result.status_code==200,result.text
    repeat=await client.post(url+'/class-feature',headers=headers,json=payload)
    assert repeat.json()==result.json()
    await db_session.refresh(caster);await db_session.refresh(combat)
    assert caster.class_resources['wild_shape_remaining']==1 and caster.class_resources['wild_shape_hp']==34
    assert result.json()['actor_state']['ac']==11
    attack=await client.post(url+'/attack-roll',headers=headers,json={'request_id':str(uuid4()),'combat_id':combat.id,
        'entity_id':caster.id,'target_id':'target','action_type':'melee','expected_turn_token':body['expected_turn_token']})
    assert attack.status_code==200,attack.text
    assert attack.json()['damage_dice']=='1d8+4'
    pending=attack.json()['pending_attack_id']
    damage=await client.post(url+'/damage-roll',headers=headers,json={'pending_attack_id':pending})
    assert damage.status_code==200,damage.text
    again=await client.post(url+'/attack-roll',headers=headers,json={'request_id':str(uuid4()),'combat_id':combat.id,
        'entity_id':caster.id,'target_id':'target','action_type':'melee','expected_turn_token':body['expected_turn_token']})
    assert again.status_code==200,again.text
    assert again.json()['damage_dice']=='2d6+4'
