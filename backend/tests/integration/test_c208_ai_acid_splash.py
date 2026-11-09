"""AI Acid Splash keeps the explicit target plan through the actual AI command."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def arrange(db, fixture, monkeypatch, *, caster_kind, target_count=2):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = fixture
    if caster_kind == 'enemy':
        hero.hp_current = 100
        hero.known_spells = hero.cantrips = []
        hero.derived = {**hero.derived, 'hp_max': 100}
        second = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
            name='Second acid target', race='Human', char_class='Wizard', level=5,
            is_player=True, ability_scores=hero.ability_scores, derived=hero.derived,
            hp_current=100, known_spells=[], cantrips=[], spell_slots={}, equipment={},
            conditions=[], condition_durations={}, class_resources={})
        db.add(second)
        enemy = {'id': 'acid-caster', 'name': 'AI Acid Caster', 'level': 5,
            'hp_current': 100, 'known_spells': ['酸液飞溅'], 'spell_slots': {},
            'conditions': [], 'condition_durations': {},
            'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15, 'spell_attack_bonus': 6}}
        session.game_state = {**session.game_state, 'enemies': [enemy], 'companion_ids': [second.id]}
        caster_id, targets = enemy['id'], [hero.id, second.id][:target_count]
        combat.turn_order = [{'character_id': caster_id, 'is_enemy': True},
            {'character_id': hero.id, 'is_player': True}, {'character_id': second.id, 'is_player': True}]
        combat.entity_positions = {caster_id: {'x': 1, 'y': 1},
            hero.id: {'x': 6, 'y': 5}, second.id: {'x': 7, 'y': 5}}
    else:
        second = None
        set_character_control(session, hero, user_id=None)
        caster_id, targets = hero.id, ['target', 'second'][:target_count]
    await db.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '酸液飞溅',
        'target_id': targets[0], '_acid_targets': targets, '_planned': True,
        'reason': 'explicit independent acid targets'})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    return session, hero, second, combat, headers, caster_id, targets, decision


@pytest.mark.parametrize('caster_kind', ['enemy', 'companion'])
@pytest.mark.parametrize('target_count', [1, 2])
async def test_ai_acid_keeps_only_selected_targets_and_independent_dex_results(
        client, db_session, acid_battle, combat_server_dice, monkeypatch, caster_kind, target_count):
    session, hero, second, combat, headers, caster_id, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind=caster_kind, target_count=target_count)
    combat_server_dice(d20=[1, 20], damage=[3])
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    response = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    rows = result['target_results']
    assert [r['target_id'] for r in rows] == targets, response.text
    assert [r['save']['d20'] for r in rows] == [1, 20][:target_count]
    assert [r['damage'] for r in rows] == [6, 0][:target_count]
    for row in (session, hero, combat, *([second] if second else [])):
        await db_session.refresh(row)
    if caster_kind == 'enemy':
        assert hero.hp_current == 94 and second.hp_current == 100
    else:
        assert [e['hp_current'] for e in session.game_state['enemies']] == [94, 100, 100]
        assert hero.spell_slots == {'1st': 3}
    assert decision.await_count == 1
    before = deepcopy((session.game_state, hero.hp_current, hero.spell_slots,
                       combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).status_code == 409
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and '_acid_targets' not in snapshot.text
    assert 'ai_spell_continuation' not in snapshot.text
    for row in (session, hero, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, hero.hp_current, hero.spell_slots,
                      combat.turn_states, session.combat_revision)


async def test_ai_acid_uses_one_damage_roll_for_two_failed_saves(
        client, db_session, acid_battle, combat_server_dice, monkeypatch):
    session, hero, _, combat, headers, _, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='companion')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1]['resistances'] = ['acid']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[2, 3, 5, 6])
    response = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert response.status_code == 200, response.text
    assert [r['target_id'] for r in response.json()['target_results']] == targets
    assert [r['damage'] for r in response.json()['target_results']] == [5, 2]
    await db_session.refresh(session)
    assert [e['hp_current'] for e in session.game_state['enemies']] == [95, 98, 100]
    assert decision.await_count == 1


@pytest.mark.parametrize('fault', ['none', 'before_commit', 'after_commit'])
async def test_ai_acid_absorb_recovery_preserves_both_saves_roll_and_fees(
        client, db_session, acid_battle, combat_server_dice, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    session, hero, second, combat, headers, caster_id, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    hero.known_spells = ['Absorb Elements']
    hero.spell_slots = {'1st': 2}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[2, 3, 5, 6])
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    for row in (hero, second, session, combat):
        await db_session.refresh(row)
    assert hero.hp_current == second.hp_current == 100
    saved = deepcopy(combat.turn_states[caster_id]['ai_spell_continuation']['hit_resolution'])
    assert saved['target_ids'] == targets
    assert [saved['resolved_saves'][identity]['d20'] for identity in targets] == [1, 1]
    assert saved['acid_sequence']['shared_damage']['raw'] == 5
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    for private in ('acid_sequence', 'acid_damage', 'resolved_saves', 'ai_spell_continuation'):
        assert private not in snapshot.text
    prompt = snapshot.json()['turn_states'][hero.id]['pending_attack_reaction']
    request = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    combat_server_dice(d20=[20], damage=[6])
    if fault != 'none':
        original_commit = AsyncSession.commit
        async def fail_commit(db):
            if fault == 'after_commit':
                await original_commit(db)
            raise RuntimeError('AI acid actual commit fault')
        monkeypatch.setattr(AsyncSession, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='AI acid actual commit fault'):
            await client.post(url+'/reaction', headers=headers, json=request)
        monkeypatch.setattr(AsyncSession, 'commit', original_commit)
        for row in (hero, second, session, combat):
            await db_session.refresh(row)
        assert [hero.hp_current, second.hp_current] == ([98, 95] if fault == 'after_commit' else [100, 100])
        assert hero.spell_slots == {'1st': 1 if fault == 'after_commit' else 2}
        if fault == 'before_commit':
            assert combat.turn_states[caster_id]['ai_spell_continuation']['hit_resolution'] == saved
    final = await client.post(url+'/reaction', headers=headers, json=request)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert [r['target_id'] for r in final.json()['target_results']] == targets
    assert [r['damage'] for r in final.json()['target_results']] == [2, 5]
    assert [r['save']['d20'] for r in final.json()['target_results']] == [1, 1]
    for row in (hero, second, session, combat):
        await db_session.refresh(row)
    assert [hero.hp_current, second.hp_current] == [98, 95]
    assert hero.spell_slots == {'1st': 1}
    before = deepcopy((session.game_state, hero.class_resources, hero.hp_current,
        hero.spell_slots, second.hp_current, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == final.json()
    parent = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    assert parent.json()['target_results'] == final.json()['target_results']
    assert (await client.get(url, headers=headers)).status_code == 200
    for row in (hero, second, session, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, hero.class_resources, hero.hp_current,
        hero.spell_slots, second.hp_current, combat.turn_states, session.combat_revision)
    assert decision.await_count == 1


async def test_ai_acid_two_concentration_choices_finish_each_original_injury_once(
        client, db_session, acid_battle, combat_server_dice, monkeypatch):
    session, hero, second, combat, headers, caster_id, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    for target in (hero, second):
        target.char_class, target.level = 'Fighter', 13
        target.proficient_saves = []
        target.class_resources = {'indomitable_remaining': 1}
        target.concentration = 'Bless'
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    requests = []

    async def respond(target, reaction, expected_ability):
        snapshot = await client.get(url, headers=headers)
        prompt = snapshot.json()['turn_states'][target.id]['pending_indomitable']
        assert prompt['save_result']['ability'] == expected_ability
        request = {'character_id': target.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': reaction}
        response = await client.post(url+'/reaction', headers=headers, json=request)
        assert response.status_code == 200, response.text
        requests.append(request)
        return response

    await respond(hero, 'decline', 'dex')
    first_injury = await respond(second, 'decline', 'dex')
    assert first_injury.json()['pending_concentration']
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    # The one instantaneous injury reaches both original targets before any
    # concentration choice can alter the other target's damage conditions.
    assert [hero.hp_current, second.hp_current] == [94, 94]
    saved = combat.turn_states[caster_id]['ai_spell_continuation']['hit_resolution']
    assert saved['acid_sequence']['phase'] == 'aftermath'
    assert [saved['acid_sequence']['checkpoints'][identity]['application']['target_state']['damage']
        for identity in targets] == [6, 6]
    before_choice = deepcopy((session.game_state, hero.hp_current, hero.class_resources,
        second.hp_current, second.class_resources, combat.turn_states, session.combat_revision))
    replay_pending = await client.post(url+'/reaction', headers=headers, json=requests[-1])
    assert replay_pending.status_code == 200 and replay_pending.json()['pending_concentration'], replay_pending.text
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    assert before_choice == (session.game_state, hero.hp_current, hero.class_resources,
        second.hp_current, second.class_resources, combat.turn_states, session.combat_revision)
    combat_server_dice(d20=[20, 1], damage=[6])
    second_injury = await respond(hero, 'indomitable', 'con')
    assert second_injury.json()['pending_concentration'], second_injury.text
    await db_session.refresh(hero)
    await db_session.refresh(second)
    assert [hero.hp_current, second.hp_current] == [94, 94]
    combat_server_dice(d20=[20], damage=[6])
    final = await respond(second, 'indomitable', 'con')
    assert not final.json()['pending_save']
    assert [r['target_id'] for r in final.json()['target_results']] == targets
    assert [r['save']['d20'] for r in final.json()['target_results']] == [1, 1]
    for target in (hero, second):
        await db_session.refresh(target)
        assert target.hp_current == 94 and target.class_resources['indomitable_remaining'] == 0
        assert target.concentration == 'Bless'
    for request in requests:
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['target_results'] == final.json()['target_results']
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    before = deepcopy((session.game_state, hero.hp_current, hero.class_resources,
        second.hp_current, second.class_resources, combat.turn_states, session.combat_revision))
    # Pure save/concentration parents preserve the existing stale-turn boundary.
    parent = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert parent.status_code == 409, parent.text
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, hero.hp_current, hero.class_resources,
        second.hp_current, second.class_resources, combat.turn_states, session.combat_revision)
    assert decision.await_count == 1


async def test_ai_acid_original_second_target_survives_caster_death_to_rebuke(
        client, db_session, acid_battle, combat_server_dice, monkeypatch):
    session, hero, second, combat, headers, caster_id, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    hero.known_spells, hero.spell_slots = ['Hellish Rebuke'], {'1st': 2}
    session.game_state = {**session.game_state, 'enemies': [
        {**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    await db_session.refresh(hero)
    await db_session.refresh(second)
    assert [hero.hp_current, second.hp_current] == [94, 94]
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    request = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'hellish_rebuke'}
    combat_server_dice(d20=[20], damage=[6])
    final = await client.post(url+'/reaction', headers=headers, json=request)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert [r['target_id'] for r in final.json()['target_results']] == targets
    assert [r['damage'] for r in final.json()['target_results']] == [6, 6]
    for row in (hero, second, session):
        await db_session.refresh(row)
    assert [hero.hp_current, second.hp_current] == [94, 94]
    assert session.game_state['enemies'][0]['hp_current'] == 0
    assert hero.spell_slots == {'1st': 1}
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == final.json()
    assert decision.await_count == 1


async def test_ai_acid_pending_and_saved_parent_require_current_driver_after_host_transfer(
        client, db_session, acid_battle, combat_server_dice, monkeypatch):
    session, hero, second, combat, headers, _, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    guest = User(id=str(uuid4()), username='acid-current-driver-'+uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    second.user_id = guest.id
    set_character_control(session, hero, user_id=hero.user_id)
    set_character_control(session, second, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=second.id,
            role='player', last_seen_at=datetime.utcnow())])
    hero.known_spells, hero.spell_slots = ['Absorb Elements'], {'1st': 2}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[1, 1], damage=[3])
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    request = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    transferred = await client.post(f'/game/rooms/{session.id}/transfer', headers=headers,
        json={'new_host_user_id': guest.id})
    assert transferred.status_code == 200, transferred.text
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).status_code == 403
    assert (await client.post(url+'/reaction', headers=guest_headers, json=request)).status_code == 403
    # The original human defender still owns this reaction despite a new AI driver.
    done = await client.post(url+'/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert [r['target_id'] for r in done.json()['target_results']] == targets
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    before = deepcopy((session.game_state, hero.hp_current, hero.spell_slots,
        second.hp_current, combat.turn_states, session.combat_revision))
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).status_code == 403
    parent = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert parent.status_code == 200 and parent.json()['target_results'] == done.json()['target_results']
    assert (await client.post(url+'/reaction', headers=guest_headers, json=request)).status_code == 403
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == done.json()
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, hero.hp_current, hero.spell_slots,
        second.hp_current, combat.turn_states, session.combat_revision)
    assert decision.await_count == 1


async def test_ai_acid_second_target_cutting_words_reduces_shared_roll_before_either_injury(
        client, db_session, acid_battle, combat_server_dice, monkeypatch):
    session, hero, second, combat, headers, caster_id, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    hero.known_spells, hero.spell_slots = ['Absorb Elements'], {'1st': 2}
    second.char_class, second.subclass = 'Bard', 'College of Lore'
    second.derived = {**second.derived,
        'subclass_effects': {'cutting_words': True, 'inspiration_die': 'd8'}}
    second.class_resources = {'bardic_inspiration_remaining': 2}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    body = {'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[1, 1], damage=[2, 3])
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    first = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    absorb = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': first['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    pending_words = await client.post(url+'/reaction', headers=headers, json=absorb)
    assert pending_words.status_code == 200 and pending_words.json()['pending_defense'], pending_words.text
    for row in (hero, second, combat):
        await db_session.refresh(row)
    assert [hero.hp_current, second.hp_current] == [100, 100]
    assert hero.spell_slots == {'1st': 1}
    saved = deepcopy(combat.turn_states[caster_id]['ai_spell_continuation']['hit_resolution'])
    assert saved['acid_sequence']['phase'] == 'defenses'
    assert saved['acid_sequence']['shared_damage']['raw'] == 5
    assert [saved['resolved_saves'][identity]['d20'] for identity in targets] == [1, 1]
    snapshot = await client.get(url, headers=headers)
    assert 'acid_sequence' not in snapshot.text and 'shared_cutting_words' not in snapshot.text
    second_prompt = snapshot.json()['turn_states'][second.id]['pending_attack_reaction']
    assert any(option['type'] == 'cutting_words_damage' for option in second_prompt['options'])
    assert saved['acid_damage']['raw_damage_effective'] == 5
    words = {'character_id': second.id, 'combat_id': combat.id,
        'pending_reaction_id': second_prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
    combat_server_dice(d20=[20], damage=[2])
    done = await client.post(url+'/reaction', headers=headers, json=words)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert [r['target_id'] for r in done.json()['target_results']] == targets
    assert [r['save']['d20'] for r in done.json()['target_results']] == [1, 1]
    assert [r['damage'] for r in done.json()['target_results']] == [1, 3]
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    assert [hero.hp_current, second.hp_current] == [99, 97]
    assert hero.spell_slots == {'1st': 1}
    assert second.class_resources['bardic_inspiration_remaining'] == 1
    before = deepcopy((session.game_state, hero.hp_current, hero.spell_slots,
        second.hp_current, second.class_resources, combat.turn_states, session.combat_revision))
    combat_server_dice(d20=[20], damage=[6])
    for request in (absorb, words):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['target_results'] == done.json()['target_results']
    parent = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert parent.status_code == 200 and parent.json()['target_results'] == done.json()['target_results']
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    assert before == (session.game_state, hero.hp_current, hero.spell_slots,
        second.hp_current, second.class_resources, combat.turn_states, session.combat_revision)
    assert decision.await_count == 1
