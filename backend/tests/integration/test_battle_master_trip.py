"""Hit-bound maneuvers, nonmagical saves, and independent player decisions."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def trip_battle(battle, sample_character, db_session):
    session, combat, headers, body, calls = battle
    hero = sample_character
    hero.level, hero.subclass = 10, 'Battle Master'
    hero.derived = calc_derived('Fighter', 10, hero.ability_scores, hero.subclass)
    hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'damage': '2d6', 'damage_type': 'slashing'}]}
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['trip', 'precision', 'rally']}
    combat.turn_states = {hero.id: {'reaction_used': True}}
    await db_session.commit()
    return session, combat, hero, headers, body, calls


@pytest.mark.parametrize('kind', ['fail', 'success', 'crit', 'resistance', 'huge', 'immune', 'legendary', 'ranged', 'decline', 'legacy'])
async def test_trip_attached_to_hit_damage_and_saved_once(client, db_session, trip_battle, monkeypatch, kind):
    session, combat, hero, headers, body, calls = trip_battle
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    if kind == 'huge': enemy['size'] = 'Huge'
    if kind == 'immune': enemy['condition_immunities'] = ['prone']
    if kind == 'resistance': enemy['resistances'] = ['slashing']
    if kind == 'legendary': enemy['legendary_resistances'] = 1
    session.game_state = state
    if kind == 'ranged':
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3, 'damage': '1d8', 'damage_type': 'piercing'}]}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 5}}
        body = {**body, 'action_type': 'ranged'}
    await db_session.commit()
    rolls = iter([20 if kind == 'crit' else 15, 20 if kind == 'success' else 1])
    def rng(low, high):
        calls.append(high)
        return next(rolls) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    request = body if kind != 'legacy' else {**body, 'action_text': 'attack'}
    route = '/action' if kind == 'legacy' else '/attack-roll'
    attack = await client.post(url + route, headers=headers, json=request)
    assert attack.status_code == 200 and attack.json()['pending_maneuver'], attack.text
    prompt = attack.json()['reaction_prompt']
    assert [o['type'] for o in prompt['options']] == ['trip_attack']
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).status_code == 409
    answer = {'character_id': hero.id, 'combat_id': combat.id,
        'reaction_type': 'decline' if kind == 'decline' else 'trip_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    selected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert selected.status_code == 200, selected.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == selected.json()
    if kind != 'decline':
        maneuver = selected.json()['maneuver']
        if kind not in {'huge', 'immune'}: assert maneuver['save_dc'] == 15
        assert not maneuver.get('save_pending')
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    results = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    result = results[0].json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if kind == 'decline' else 2)
    assert combat.turn_states[hero.id]['reaction_used'] and combat.turn_states[hero.id]['attacks_made'] == 1
    expected = 21 if kind == 'crit' else 9 if kind == 'decline' else 8 if kind == 'ranged' else 6 if kind == 'resistance' else 12
    assert result['total_damage'] == expected
    if kind != 'decline':
        assert result['maneuver_damage']['rolls'] == [3] * (2 if kind == 'crit' else 1)
        tripped = kind not in {'success', 'huge', 'immune', 'legendary'}
        assert ('prone' in session.game_state['enemies'][0].get('conditions', [])) == tripped
        assert ('prone' in result['target_state'].get('conditions', [])) == tripped
        assert result['maneuver_effect']['condition'] == ('prone' if tripped else None)
    if kind == 'legendary': assert session.game_state['enemies'][0]['legendary_resistances_remaining'] == 0
    assert calls.count(20) == (1 if kind in {'huge', 'immune', 'decline'} else 2)
    if kind == 'legacy':
        replay = await client.post(url + route, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json()['total_damage'] == expected, replay.text


@pytest.mark.parametrize('bardic,choice,fault', [
    (None, 'decline', None), (None, 'indomitable', None),
    ('decline', 'indomitable', None), ('bardic_maneuver_save', 'indomitable', None),
    (None, 'indomitable', 'before'), (None, 'indomitable', 'after'),
])
@pytest.mark.parametrize('maneuver', ['trip', 'goading', 'menacing', 'pushing', 'disarm'])
async def test_target_player_controls_save_then_attacker_resumes(client, db_session, trip_battle,
        sample_user, monkeypatch, bardic, choice, fault, maneuver):
    session, combat, hero, headers, body, calls = trip_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': [maneuver, 'precision', 'rally']}
    guest = User(id=str(uuid4()), username='trip-guest', password_hash='unused')
    scores = dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id, is_player=True,
        name='Defender', race='Human', char_class='Fighter', level=9, hp_current=50,
        ability_scores=scores, derived=calc_derived('Fighter', 9, scores),
        class_resources={'indomitable_remaining': 1, **({'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}} if bardic else {})})
    defender.derived = {**defender.derived, 'ac': 10, 'hp_max': 50}
    if maneuver == 'disarm':
        defender.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    db_session.add_all([guest, defender,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=defender.id, role='player')])
    combat.turn_order = [*combat.turn_order, {'character_id': defender.id, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 5, 'y': 6}}
    combat.turn_states = {**combat.turn_states, defender.id: {'reaction_used': True}}
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    d20s = iter([15, 1, 20, 20])
    def rng(low, high):
        calls.append(high)
        return next(d20s) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    body = {**body, 'target_id': defender.id}
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': f'{maneuver}_attack', 'target_id': defender.id,
        'pending_reaction_id': attack.json()['reaction_prompt']['pending_reaction_id'],
        **({'maneuver_distance_ft': 15} if maneuver == 'pushing' else {}),
        **({'maneuver_item_key': attack.json()['reaction_prompt']['options'][0]['maneuver_item_key']} if maneuver == 'disarm' else {})})
    assert selected.status_code == 200 and selected.json()['pending_save'], selected.text
    assert selected.json()['reaction_prompt'] is None
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).status_code == 409
    assert (await client.post(url + '/ai-turn', headers=headers, json={})).status_code == 409
    key = 'pending_maneuver_save' if bardic else 'pending_indomitable'
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert 'pending_attack' not in snapshot['turn_states'][hero.id]
    prompt = snapshot['turn_states'][defender.id][key]
    assert calls == [20, 20]  # The first save is retained before either optional-resource choice.
    host_view = (await client.get(url, headers=headers)).json()
    assert key not in host_view['turn_states'][defender.id]
    if bardic:
        assert '当前总值' in prompt['context'] and '失败' not in prompt['context']
        bardic_answer = {'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': bardic,
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': defender.id}
        assert (await client.post(url + '/reaction', headers=headers, json=bardic_answer)).status_code == 403
        result = await client.post(url + '/reaction', headers=guest_headers, json=bardic_answer)
        assert result.status_code == 200 and result.json()['pending_save'], result.text
        assert 'continuation' not in result.json()['reaction_prompt']
        prompt = result.json()['reaction_prompt']
        assert (await client.post(url + '/reaction', headers=guest_headers, json=bardic_answer)).json() == result.json()
    answer = {'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': defender.id}
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    await db_session.refresh(defender)
    assert defender.hp_current == 50 and 'prone' not in (defender.conditions or [])
    if fault:
        from services import combat_maneuver_save_service as service
        original = service.commit_revisioned
        async def fail(db, session, **kwargs):
            if fault == 'after': await original(db, session, **kwargs)
            raise RuntimeError('trip choice fault')
        monkeypatch.setattr(service, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='trip choice fault'):
            await client.post(url + '/reaction', headers=guest_headers, json=answer)
        monkeypatch.setattr(service, 'commit_revisioned', original)
        await db_session.refresh(defender)
        assert defender.class_resources['indomitable_remaining'] == (1 if fault == 'before' else 0)
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=guest_headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    assert result['attack_save_resolved'] and not result['pending_save']
    assert 'pending_attack' not in result['turn_state']
    replay = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    assert replay.json()['maneuver']['save_result']['success'] == (choice == 'indomitable')
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=damage_body)).status_code == 403
    damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert damage.status_code == 200, damage.text
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == damage.json()
    await db_session.refresh(defender)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert defender.hp_current == 38
    if maneuver == 'pushing':
        assert damage.json()['maneuver_effect']['distance_ft'] == (15 if choice == 'decline' else 0)
    elif maneuver == 'disarm':
        assert damage.json()['maneuver_effect']['dropped'] == (choice == 'decline')
        assert len(defender.equipment['weapons']) == int(choice != 'decline')
    else:
        assert ({'trip': 'prone', 'goading': 'goaded', 'menacing': 'frightened'}[maneuver] in defender.conditions) == (choice == 'decline')
    assert defender.class_resources['indomitable_remaining'] == int(choice == 'decline')
    if bardic: assert defender.class_resources['bardic_inspiration']['uses_remaining'] == int(bardic == 'decline')
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1 and combat.turn_states[defender.id]['reaction_used']
    assert not combat.turn_states[hero.id].get('pending_attack')


@pytest.mark.parametrize('mode', ['rage', 'exhaustion', 'automatic', 'higher_dex', 'paralyzed'])
async def test_trip_uses_nonmagical_save_rules(client, db_session, trip_battle, monkeypatch, mode):
    session, combat, hero, headers, body, calls = trip_battle
    from services.eldritch_knight_service import STRIKE_KEY
    hero.condition_durations = {STRIKE_KEY: {'combat_id': str(combat.id), 'targets': {'target': 2}}}
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy['ability_scores'] = dict(str=10, dex=10, con=10, int=10, wis=10, cha=10)
    if mode == 'rage': enemy['class_resources'] = {'raging': True}
    if mode == 'exhaustion': enemy['condition_durations'] = {'exhaustion_level': 3}
    if mode == 'automatic':
        enemy.update(char_class='Fighter', level=9, class_resources={'indomitable_remaining': 1})
    if mode == 'higher_dex':
        hero.ability_scores = {**hero.ability_scores, 'dex': 20}
        hero.derived = calc_derived('Fighter', 10, hero.ability_scores, hero.subclass)
    if mode == 'paralyzed': enemy['conditions'] = ['paralyzed']
    session.game_state = state
    await db_session.commit()
    d20s = iter([15, 15, 1] if mode == 'paralyzed' else [15, 1, 20])
    def rng(low, high):
        calls.append(high)
        return next(d20s) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    hit = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    result = await client.post(url + '/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'target_id': 'target', 'reaction_type': 'trip_attack',
        'pending_reaction_id': hit['reaction_prompt']['pending_reaction_id']})
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    save = result.json()['maneuver']['save_result']
    assert save['success'] == (mode in {'rage', 'automatic'})
    assert save['dc'] == (17 if mode == 'higher_dex' else 15)
    assert save['advantage'] == (mode == 'rage')
    assert save['disadvantage'] == (mode == 'exhaustion')
    assert save['auto_fail'] == (mode == 'paralyzed')
    if mode == 'automatic':
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['class_resources']['indomitable_remaining'] == 0
    await db_session.refresh(hero)
    assert hero.condition_durations[STRIKE_KEY]['targets'] == {'target': 2}
    assert calls.count(20) == (2 if mode == 'higher_dex' else 3)


@pytest.mark.parametrize('step,when', [('choice', 'before'), ('choice', 'after'), ('damage', 'before'), ('damage', 'after')])
async def test_trip_hit_save_and_damage_commit_faults_do_not_double_spend(client, db_session, trip_battle, monkeypatch, step, when):
    from services import combat_precision_attack_service
    from api.combat import attack_rolls
    session, combat, hero, headers, body, calls = trip_battle
    def rng(low, high):
        value = 15 if not calls else 1
        calls.append(high)
        return value if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    hit = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': 'target',
        'reaction_type': 'trip_attack', 'pending_reaction_id': hit['reaction_prompt']['pending_reaction_id']}
    damage_body = {'pending_attack_id': hit['pending_attack_id']}
    module = combat_precision_attack_service if step == 'choice' else attack_rolls
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if when == 'after': await original(db, session, **kwargs)
        raise RuntimeError('trip fault')
    if step == 'damage':
        assert (await client.post(url + '/reaction', headers=headers, json=choice)).status_code == 200
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='trip fault'):
        await client.post(url + ('/reaction' if step == 'choice' else '/damage-roll'), headers=headers,
            json=choice if step == 'choice' else damage_body)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if step == 'choice' and when == 'before' else 2)
    assert session.game_state['enemies'][0]['hp_current'] == (88 if step == 'damage' and when == 'after' else 100)
    if step == 'choice':
        assert (await client.post(url + '/reaction', headers=headers, json=choice)).status_code == 200
    result = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert result.status_code == 200 and result.json()['total_damage'] == 12, result.text
    before = list(calls)
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == result.json()
    assert before == calls
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2
