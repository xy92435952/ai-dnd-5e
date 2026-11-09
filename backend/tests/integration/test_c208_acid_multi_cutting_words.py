"""D2: multiple Cutting Words rolls affect one Acid Splash roll by maximum only."""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401
from tests.integration.test_c208_acid_ready import acid_ready, release_prompt, enemy_ready_move  # noqa: F401
from tests.integration.test_c208_ai_acid_splash import arrange

pytestmark = pytest.mark.integration


def bard(character):
    character.char_class, character.subclass, character.level = 'Bard', 'College of Lore', 5
    character.hp_current = 100
    character.known_spells, character.cantrips = [], []
    character.class_resources = {'bardic_inspiration_remaining': 2}
    character.derived = {**(character.derived or {}), 'hp_max': 100, 'ac': 10, 'speed': 30,
        'subclass_effects': {'cutting_words': True, 'inspiration_die': 'd8'}}


@pytest.fixture
async def two_bards(db_session, acid_battle):
    session, caster, combat, headers, body = acid_battle
    guest = User(id=str(uuid4()), username=f'acid-words-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    targets = []
    for index, owner in enumerate((caster.user_id, guest.id)):
        target = Character(id=str(uuid4()), session_id=session.id, user_id=owner, is_player=index == 1,
            name=f'Shared-roll Bard {index}', char_class='Bard', race='Human', level=5,
            hp_current=100, ability_scores=deepcopy(caster.ability_scores), derived={},
            conditions=[], condition_durations={}, equipment={}, spell_slots={})
        bard(target)
        db_session.add(target)
        targets.append(target)
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    session.game_state = {**session.game_state, 'companion_ids': [target.id for target in targets]}
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id,
        character_id=caster.id, role='host'), SessionMember(session_id=session.id,
        user_id=guest.id, character_id=targets[1].id, role='player')])
    for target in targets:
        set_character_control(session, target, user_id=target.user_id)
    combat.turn_order = [*combat.turn_order, *[{'character_id': target.id, 'is_player': True} for target in targets]]
    combat.entity_positions = {**combat.entity_positions,
        targets[0].id: {'x': 6, 'y': 6}, targets[1].id: {'x': 7, 'y': 6}}
    body['target_ids'] = [target.id for target in targets]
    await db_session.commit()
    owners = [headers, {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}]
    return session, caster, combat, headers, body, targets, owners


async def choice(client, url, combat, target, headers):
    response = await client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    assert 'shared_cutting_words' not in response.text and 'acid_sequence' not in response.text
    states = response.json()['turn_states']
    assert 'pending_attack_reaction' in states[target.id], {'target': target.id,
        'states': {key: {name: value for name, value in state.items() if name.startswith('pending_')}
            for key, state in states.items()}}
    prompt = states[target.id]['pending_attack_reaction']
    assert any(option['type'] == 'cutting_words_damage' for option in prompt['options'])
    return {'character_id': target.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}


async def mechanical_state(db, session, combat, targets):
    for item in (session, combat, *targets):
        await db.refresh(item)
    return deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, combat.current_turn_index,
        [(target.hp_current, target.class_resources, target.spell_slots) for target in targets]))


async def start_ordinary(client, fixture, combat_server_dice, entry='spell'):
    session, _, _, headers, body, _, _ = fixture
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1, 1], damage=[3])
    response = await client.post(url + '/' + entry, headers=headers, json=body)
    assert response.status_code == 200, response.text
    parent_route, parent_body = '/' + entry, body
    if entry == 'spell-roll':
        parent_route = '/spell-confirm'
        parent_body = {'pending_spell_id': response.json()['pending_spell_id']}
        response = await client.post(url + parent_route, headers=headers, json=parent_body)
    assert response.status_code == 200 and response.json()['pending_defense'], response.text
    return url, parent_route, parent_body


async def first_choice(client, db, fixture, combat_server_dice, url, roll):
    session, caster, combat, _, _, targets, owners = fixture
    request = await choice(client, url, combat, targets[0], owners[0])
    combat_server_dice(d20=[20], damage=[roll])
    response = await client.post(url + '/reaction', headers=owners[0], json=request)
    assert response.status_code == 200 and response.json()['pending_defense'], response.text
    await mechanical_state(db, session, combat, targets)
    assert [target.hp_current for target in targets] == [100, 100]
    assert [target.class_resources['bardic_inspiration_remaining'] for target in targets] == [1, 2]
    pending = combat.turn_states[caster.id]['pending_spell']
    sequence = pending['acid_sequence']
    assert sequence['phase'] == 'defenses'
    assert sequence['shared_damage']['raw'] == 6
    assert sequence['shared_damage']['dice']['base_roll']['rolls'] == [3, 3]
    assert sequence['checkpoints'][targets[0].id]['shared_cutting_words'] == roll
    assert [sequence['checkpoints'][target.id]['save_result']['d20'] for target in targets] == [1, 1]
    return request, response.json()


@pytest.mark.parametrize('entry,rolls', [('spell', (2, 4)), ('spell-roll', (4, 2)),
    ('spell', (3, 3)), ('spell-roll', (2, 8))])
async def test_two_bards_keep_largest_roll_and_each_paid_choice(client, db_session,
        two_bards, combat_server_dice, monkeypatch, entry, rolls):
    session, caster, combat, headers, _, targets, owners = two_bards
    url, route, payload = await start_ordinary(client, two_bards, combat_server_dice, entry)
    first, _ = await first_choice(client, db_session, two_bards, combat_server_dice, url, rolls[0])
    second = await choice(client, url, combat, targets[1], owners[1])
    rejected = await client.post(url + '/reaction', headers=owners[0], json=second)
    assert rejected.status_code == 403
    combat_server_dice(d20=[20], damage=[rolls[1]])
    done = await client.post(url + '/reaction', headers=owners[1], json=second)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    parent = await client.post(url + route, headers=headers, json=payload)
    assert parent.status_code == 200, parent.text
    result = parent.json()
    expected = max(0, 6 - max(rolls))
    assert [row['damage'] for row in result['target_results']] == [expected, expected]
    assert [row['save']['d20'] for row in result['target_results']] == [1, 1]
    assert result['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert result['dice_detail']['shared_damage_reduction'] == min(6, max(rolls))
    before = await mechanical_state(db_session, session, combat, targets)
    assert [target.hp_current for target in targets] == [100 - expected] * 2
    assert [target.class_resources['bardic_inspiration_remaining'] for target in targets] == [1, 1]
    assert all(combat.turn_states[target.id]['reaction_used'] for target in targets)

    from services import dnd_dice
    def no_roll(*_):
        raise AssertionError('A paid CW replay must not roll again')
    monkeypatch.setattr(dnd_dice.random, 'randint', no_roll)
    for request, owner, roll in zip((first, second), owners, rolls):
        replay = await client.post(url + '/reaction', headers=owner, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['reaction_effect']['cutting_words']['roll'] == roll
    assert (await client.post(url + route, headers=headers, json=payload)).json() == result
    assert before == await mechanical_state(db_session, session, combat, targets)


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_second_bard_transaction_retry_keeps_first_roll_and_cost(client, db_session,
        two_bards, combat_server_dice, monkeypatch, fault):
    from services import state_revision_service as revisions
    session, _, combat, headers, _, targets, owners = two_bards
    url, route, payload = await start_ordinary(client, two_bards, combat_server_dice)
    first, _ = await first_choice(client, db_session, two_bards, combat_server_dice, url, 4)
    second = await choice(client, url, combat, targets[1], owners[1])
    saved = await mechanical_state(db_session, session, combat, targets)
    original_commit = revisions.commit_revisioned

    async def fail_commit(db, current, **kwargs):
        if fault == 'after_commit':
            await original_commit(db, current, **kwargs)
        raise RuntimeError('injected second Bard commit failure')

    monkeypatch.setattr(revisions, 'commit_revisioned', fail_commit)
    combat_server_dice(d20=[20], damage=[2])
    with pytest.raises(RuntimeError, match='injected second Bard commit failure'):
        await client.post(url + '/reaction', headers=owners[1], json=second)
    monkeypatch.setattr(revisions, 'commit_revisioned', original_commit)
    current = await mechanical_state(db_session, session, combat, targets)
    if fault == 'before_commit':
        assert current == saved
    combat_server_dice(d20=[20], damage=[2 if fault == 'before_commit' else 8])
    done = await client.post(url + '/reaction', headers=owners[1], json=second)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    parent = await client.post(url + route, headers=headers, json=payload)
    assert [row['damage'] for row in parent.json()['target_results']] == [2, 2]
    assert done.json()['reaction_effect']['cutting_words']['roll'] == 2
    before = await mechanical_state(db_session, session, combat, targets)
    assert [target.class_resources['bardic_inspiration_remaining'] for target in targets] == [1, 1]
    for request, owner in zip((first, second), owners):
        answer = await client.post(url + '/reaction', headers=owner, json=request)
        assert answer.status_code == 200 and not answer.json()['pending_save'], answer.text
    assert before == await mechanical_state(db_session, session, combat, targets)


@pytest.mark.parametrize('rolls', [(4, 2), (2, 4), (3, 3)])
async def test_second_cw_effect_reports_incremental_max_reduction(client, db_session,
        two_bards, combat_server_dice, rolls):
    session, _, combat, _, _, targets, owners = two_bards
    url, _, _ = await start_ordinary(client, two_bards, combat_server_dice)
    await first_choice(client, db_session, two_bards, combat_server_dice, url, rolls[0])
    request = await choice(client, url, combat, targets[1], owners[1])
    combat_server_dice(d20=[20], damage=[rolls[1]])
    answer = await client.post(url + '/reaction', headers=owners[1], json=request)
    assert answer.status_code == 200, answer.text
    effect = answer.json()['reaction_effect']
    before, after = 6 - rolls[0], 6 - max(rolls)
    assert effect['cutting_words']['roll'] == rolls[1]
    assert (effect['damage_roll_before'], effect['damage_roll_after']) == (before, after)
    assert (effect['original_damage'], effect['reduced_damage'], effect['damage_prevented']) == (before, after, before - after)
    saved = await mechanical_state(db_session, session, combat, targets)
    combat_server_dice(d20=[20], damage=[8])
    replay = await client.post(url + '/reaction', headers=owners[1], json=request)
    assert replay.status_code == 200, replay.text
    assert replay.json()['reaction_effect'] == effect
    assert saved == await mechanical_state(db_session, session, combat, targets)


async def answer_pair(client, db, session, combat, targets, headers, combat_server_dice, url):
    requests = []
    for index, (target, roll) in enumerate(zip(targets, (4, 2))):
        request = await choice(client, url, combat, target, headers)
        combat_server_dice(d20=[20], damage=[roll])
        answer = await client.post(url + '/reaction', headers=headers, json=request)
        assert answer.status_code == 200, answer.text
        requests.append(request)
        await mechanical_state(db, session, combat, targets)
        if index == 0:
            assert answer.json().get('pending_defense') or answer.json().get('pending_movement'), answer.text
            assert [target.hp_current for target in targets] == [100, 100]
            assert [target.class_resources['bardic_inspiration_remaining'] for target in targets] == [1, 2]
    assert [target.hp_current for target in targets] == [98, 98]
    assert [target.class_resources['bardic_inspiration_remaining'] for target in targets] == [1, 1]
    return requests, answer.json()


async def test_ai_pair_uses_maximum_and_finishes_original_parent_once(client, db_session,
        acid_battle, combat_server_dice, monkeypatch):
    session, hero, second, combat, headers, _, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    bard(hero)
    bard(second)
    guest = User(id=str(uuid4()), username='acid-cw-driver-' + uuid4().hex, password_hash='unused')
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
    await db_session.commit()
    url, body = f'/game/combat/{session.id}', {'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[1, 1], damage=[3])
    started = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert started.status_code == 200 and started.json()['pending_defense'], started.text
    first = await choice(client, url, combat, hero, headers)
    combat_server_dice(d20=[20], damage=[4])
    waiting = await client.post(url + '/reaction', headers=headers, json=first)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    await mechanical_state(db_session, session, combat, [hero, second])
    assert [hero.hp_current, second.hp_current] == [100, 100]
    assert [row.class_resources['bardic_inspiration_remaining'] for row in (hero, second)] == [1, 2]
    transferred = await client.post(f'/game/rooms/{session.id}/transfer', headers=headers,
        json={'new_host_user_id': guest.id})
    assert transferred.status_code == 200, transferred.text
    paused = await mechanical_state(db_session, session, combat, [hero, second])
    from services import dnd_dice
    def no_roll(*_):
        raise AssertionError('An AI CW parent replay must not roll again')
    monkeypatch.setattr(dnd_dice.random, 'randint', no_roll)
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    replay = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert replay.status_code == 200 and replay.json()['pending_defense'], replay.text
    assert decision.await_count == 1
    assert paused == await mechanical_state(db_session, session, combat, [hero, second])
    second_request = await choice(client, url, combat, second, guest_headers)
    assert (await client.post(url + '/reaction', headers=headers, json=second_request)).status_code == 403
    combat_server_dice(d20=[20], damage=[2])
    completed = await client.post(url + '/reaction', headers=guest_headers, json=second_request)
    assert completed.status_code == 200 and not completed.json()['pending_save'], completed.text
    done = completed.json()
    assert [row['target_id'] for row in done['target_results']] == targets
    assert [row['damage'] for row in done['target_results']] == [2, 2]
    assert [row['save']['d20'] for row in done['target_results']] == [1, 1]
    assert decision.await_count == 1
    before = await mechanical_state(db_session, session, combat, [hero, second])
    assert [hero.hp_current, second.hp_current] == [98, 98]
    assert [row.class_resources['bardic_inspiration_remaining'] for row in (hero, second)] == [1, 1]
    monkeypatch.setattr(dnd_dice.random, 'randint', no_roll)
    for request, owner, roll in zip((first, second_request), (headers, guest_headers), (4, 2)):
        replay = await client.post(url + '/reaction', headers=owner, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['reaction_effect']['cutting_words']['roll'] == roll
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    parent = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert parent.status_code == 200, parent.text
    assert [row['damage'] for row in parent.json()['target_results']] == [2, 2]
    assert decision.await_count == 1
    assert before == await mechanical_state(db_session, session, combat, [hero, second])


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_pair_keeps_maximum_and_original_movement_receipt(client, db_session,
        acid_ready, combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, mover = acid_ready
    bard(mover)
    set_character_control(session, mover, user_id=caster.user_id)
    second = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Second Ready Bard', char_class='Bard', race='Human', level=5, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={}, conditions=[], condition_durations={},
        equipment={}, spell_slots={})
    bard(second)
    db_session.add(second)
    set_character_control(session, second, user_id=caster.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [mover.id, second.id]}
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 7, 'y': 6}}
    await db_session.commit()
    if kind == 'character':
        url, movement, prompt = await release_prompt(client, db_session, acid_ready, combat_turn_intent)
        release = {'character_id': caster.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': mover.id,
            'reaction_type': 'ready_spell', 'ready_spell_target_ids': [mover.id, second.id]}
        combat_server_dice(d20=[1, 1], damage=[3])
        started = await client.post(url + '/reaction', headers=headers, json=release)
    else:
        url, movement = await enemy_ready_move(db_session, acid_ready, [mover.id, second.id])
        combat_server_dice(d20=[1, 1], damage=[3])
        started = await client.post(url + '/move', headers=headers, json=movement)
    assert started.status_code == 200 and started.json().get('pending_movement'), started.text
    requests, _ = await answer_pair(client, db_session, session, combat, [mover, second],
        headers, combat_server_dice, url)
    final = await client.post(url + '/move', headers=headers, json=movement)
    assert final.status_code == 200 and not final.json().get('pending_movement'), final.text
    result = final.json()['ready_action_results'][0]
    assert [row['damage'] for row in result['target_results']] == [2, 2]
    assert [row['save']['d20'] for row in result['target_results']] == [1, 1]
    assert result['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert result['dice_detail']['shared_damage_reduction'] == 4
    before = await mechanical_state(db_session, session, combat, [mover, second])
    combat_server_dice(d20=[20], damage=[8])
    for request, roll in zip(requests, (4, 2)):
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['reaction_effect']['cutting_words']['roll'] == roll
    assert (await client.post(url + '/move', headers=headers, json=movement)).json() == final.json()
    assert before == await mechanical_state(db_session, session, combat, [mover, second])
