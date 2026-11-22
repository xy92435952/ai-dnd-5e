"""Ordinary paid casts, nested counters and their original HTTP receipts."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_stoneskin import internal_stoneskin  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


@pytest.fixture
async def counter_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.level = 7
    caster.derived = calc_derived('Wizard', 7, caster.ability_scores, None)
    caster.known_spells = caster.prepared_spells = ['Magic Missile', 'Counterspell', 'Scorching Ray']
    caster.spell_slots = {'1st': 3, '2nd': 2, '3rd': 2, '4th': 1}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 2}, char_class='Wizard', level=7, equipment={}, class_resources={},
        derived={'ac': 10, 'hp_max': 100, 'spell_ability': 'int', 'ability_modifiers': {'int': 3}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body


async def start(client, battle, *, direct=False):
    s, c, combat, headers, body = battle
    url = f'/game/combat/{s.id}'
    if direct:
        result = await client.post(url + '/spell', headers=headers, json=body)
        assert result.status_code == 200, result.text
        return result.json(), '/spell', body
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    req = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=req)
    assert result.status_code == 200, result.text
    return result.json(), '/spell-confirm', req


@pytest.mark.parametrize('direct', [False, True])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_nested_counter_preserves_paid_cast_and_original_receipt(client, db_session, counter_battle, direct, reply):
    s, c, combat, headers, _ = counter_battle
    waiting, route, root = await start(client, counter_battle, direct=direct)
    assert waiting['pending_save'] and '反制法术' in waiting['narration']
    await db_session.refresh(c)
    await db_session.refresh(s)
    assert c.spell_slots['1st'] == 2 and s.game_state['enemies'][0]['spell_slots']['3rd'] == 1


    assert s.game_state['enemies'][0]['hp_current'] == 100
    saved = await prompt(client, s, c, headers)
    assert [o['spell_slot_level'] for o in saved['options']] == [3, 4]
    payload = choice(c, combat, saved, reply, **({'spell_slot_level': 4} if reply == 'counterspell' else {}))
    a, b = await asyncio.gather(*(client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    assert not result['pending_save']
    assert (result['damage'] > 0) == (reply == 'counterspell')
    await db_session.refresh(s)
    await db_session.refresh(c)
    await db_session.refresh(combat)
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert c.spell_slots == {'1st': 2, '2nd': 2, '3rd': 2, '4th': int(reply != 'counterspell')}
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    assert s.game_state['enemies'][0]['hp_current'] == 100 - result['damage']
    assert get_turn_state(combat, c.id)['action_used']
    assert bool(get_turn_state(combat, c.id).get('reaction_used')) == (reply == 'counterspell')
    replay = await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)
    assert replay.status_code == 200 and replay.json()['damage'] == result['damage'], replay.text
    assert not replay.json()['pending_save']
    bad = await client.post(f'/game/combat/{s.id}/reaction', headers=headers,
        json={**payload, 'reaction_type': 'decline' if reply == 'counterspell' else 'counterspell', 'spell_slot_level': None})
    assert bad.status_code == 409


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_multiplayer_bardic_selection_can_wait_for_counterspell(client, db_session, counter_battle, sample_user, reply):
    from models import Character, User, SessionMember
    from api.auth import create_token
    s, c, combat, headers, body = counter_battle
    guest = User(id=str(uuid4()), username='counter-bardic', password_hash='unused')
    defender = Character(id=str(uuid4()), session_id=s.id, user_id=guest.id, is_player=True,
        name='Inspired defender', race='Human', char_class='Fighter', level=7, hp_current=50,
        ability_scores=deepcopy(c.ability_scores), derived={**c.derived, 'hp_max': 50},
        conditions=[], condition_durations={}, class_resources={'bardic_inspiration': {
            'die': 'd8', 'uses_remaining': 1, 'source_character_id': 'bard'}})
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([guest, defender,
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host'),
        SessionMember(session_id=s.id, user_id=guest.id, character_id=defender.id, role='player')])
    c.known_spells = c.prepared_spells = ['Blindness/Deafness', 'Counterspell']
    combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 7, 'y': 5}}
    body.update(spell_name='失明/耳聋', spell_level=2, target_ids=[defender.id])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    _, route, root = await start(client, counter_battle)
    answer = {'character_id': defender.id, 'target_id': defender.id, 'reaction_type': 'bardic_spell_save',
        'pending_spell_id': root['pending_spell_id']}
    waiting = await react(client, s, guest_headers, answer)
    assert waiting['pending_save']
    saved = await prompt(client, s, c, headers)
    await react(client, s, headers, choice(c, combat, saved, reply))
    replay = await react(client, s, guest_headers, answer)
    assert not replay['pending_save']
    final = await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text


async def test_unanswerable_counter_cancels_without_damage(client, db_session, counter_battle):
    s, c, combat, headers, _ = counter_battle
    c.prepared_spells = ['Magic Missile']
    await db_session.commit()
    result, route, root = await start(client, counter_battle)
    assert result['damage'] == 0 and result['dice_result']['counterspelled']
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert c.spell_slots['1st'] == 2 and s.game_state['enemies'][0]['hp_current'] == 100
    assert not read_gameplay_state(s).adjudication.instant_counter_windows


@pytest.mark.parametrize('invalid', ['missing_position', 'far', 'height', 'wall', 'blinded', 'invisible', 'hands', 'used', 'no_spell', 'policy'])
async def test_unavailable_enemy_never_spends(client, db_session, counter_battle, invalid):
    s, c, combat, headers, _ = counter_battle
    enemies = deepcopy(s.game_state['enemies'])
    enemy = enemies[0]
    if invalid in {'missing_position', 'wall'}:
        # Keep the spell's own target legal while testing the countercaster.
        enemy['id'] = 'counter'
        enemies.append({'id': 'target', 'name': 'Target', 'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}})
    if invalid == 'wall':
        combat.entity_positions = {**combat.entity_positions,
            'target': {'x': 5, 'y': 6}, 'counter': {'x': 7, 'y': 5}}
        combat.turn_order = [*combat.turn_order, {'character_id': 'counter', 'is_enemy': True}]
        combat.grid_data = {'6_5': 'wall'}
    if invalid == 'far': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 18, 'y': 5}}
    if invalid == 'height': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 6, 'y': 5, 'z': 61.0}}
    if invalid == 'blinded': enemy['conditions'] = ['blinded']
    if invalid == 'invisible': c.conditions = ['invisible']
    if invalid == 'hands': enemy['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    if invalid == 'used': save_turn_state(combat, 'target', {'reaction_used': True})
    if invalid == 'no_spell': enemy['known_spells'] = enemy['prepared_spells'] = []
    if invalid == 'policy': enemy['class_resources']['counterspell_policy'] = 'never'
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    result, _, _ = await start(client, counter_battle)
    assert result['damage'] > 0 and not result.get('pending_save')
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 2


@pytest.mark.parametrize('invalid', ['slot', 'hands', 'prepared', 'range', 'incapacitated'])
async def test_changed_choice_keeps_free_decline(client, db_session, counter_battle, invalid):
    s, c, combat, headers, _ = counter_battle
    await start(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    await db_session.refresh(c)
    await db_session.refresh(combat)
    if invalid == 'slot': c.spell_slots = {'1st': 2, '3rd': 0}
    if invalid == 'hands': c.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    if invalid == 'prepared': c.prepared_spells = ['Magic Missile']
    if invalid == 'range': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 18, 'y': 5}}
    if invalid == 'incapacitated': c.conditions = ['incapacitated']
    await db_session.commit()
    updated = await prompt(client, s, c, headers)
    assert not updated['options'] and updated['can_react']
    denied = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=choice(c, combat, saved))
    assert denied.status_code == 409
    result = await react(client, s, headers, choice(c, combat, saved, 'decline'))
    assert not result['pending_save']


@pytest.mark.parametrize('slot,roll,success', [(3, 20, True), (3, 1, False), (4, None, True)])
async def test_lower_slot_uses_one_server_ability_check(client, db_session, counter_battle, monkeypatch, slot, roll, success):
    from unittest.mock import Mock
    s, c, combat, headers, _ = counter_battle
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0]['spell_slots'] = {'4th': 1}
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    dice = Mock(return_value={'rolls': [roll]})
    monkeypatch.setattr('services.instant_counterspell_service.roll_dice', dice)
    await start(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    assert 'DC 14' in saved['options'][0]['effect']
    payload = choice(c, combat, saved, spell_slot_level=slot)
    result = await react(client, s, headers, payload)
    assert (result['damage'] > 0) == success
    assert await react(client, s, headers, payload) == result
    assert dice.call_count == int(roll is not None)


async def test_public_catalog_describes_the_2014_counterspell_check(client):
    response = await client.get('/game/spells')
    assert response.status_code == 200
    spell = next(entry for entry in response.json() if entry['name_en'] == 'Counterspell')
    assert spell['casting_time'] == 'reaction' and spell['range'] == 12
    assert '本次反制所用环位' in spell['desc']
    assert '施法属性作检定' in spell['desc']


async def test_three_counters_resolve_inside_out(client, db_session, counter_battle):
    s, c, combat, headers, _ = counter_battle
    enemies = deepcopy(s.game_state['enemies'])
    enemies.append({**deepcopy(enemies[0]), 'id': 'other-mage'})
    s.game_state = {**s.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'other-mage': {'x': 7, 'y': 5}}
    await db_session.commit()
    await start(client, counter_battle)
    result = await react(client, s, headers, choice(c, combat, await prompt(client, s, c, headers)))
    assert result['damage'] == 0 and result['dice_result']['counterspelled']
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert [e['spell_slots']['3rd'] for e in s.game_state['enemies']] == [1, 1]
    assert c.spell_slots['3rd'] == 1
    assert len([e for e in result['dice_result']['counterspell_events'] if e['kind'] == 'paid']) == 3


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_effect_and_commit_faults_restore_exact_command(client, db_session, counter_battle, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import instant_counterspell_service as service
    s, c, combat, headers, _ = counter_battle
    _, route, root = await start(client, counter_battle)
    payload = choice(c, combat, await prompt(client, s, c, headers))
    real_continue, real_commit = service.continue_cast, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_continue(*args, **kwargs)
        raise RuntimeError('injected effect failure')
    async def fail_commit(instance):
        if fault == 'after_commit': await real_commit(instance)
        raise RuntimeError('injected commit failure')
    with monkeypatch.context() as patch:
        if fault == 'effect': patch.setattr(service, 'continue_cast', fail_effect)
        else: patch.setattr(AsyncSession, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    await db_session.rollback()
    for entity in (s, c, combat): await db_session.refresh(entity)
    assert c.spell_slots['3rd'] == (1 if fault == 'after_commit' else 2)
    assert bool(read_gameplay_state(s).adjudication.instant_counter_windows) == (fault != 'after_commit')
    result = await react(client, s, headers, payload)
    assert result['damage'] > 0
    assert await react(client, s, headers, payload) == result
    replay = await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)
    assert replay.json()['damage'] == result['damage']
    for entity in (s, c): await db_session.refresh(entity)
    assert c.spell_slots['1st'] == 2 and c.spell_slots['3rd'] == 1
    assert s.game_state['enemies'][0]['hp_current'] == 100 - result['damage']


async def test_force_end_settles_receipt_without_refund(client, db_session, counter_battle):
    from services.long_casting_clock_service import leave_combat_clock
    s, c, combat, headers, _ = counter_battle
    _, route, root = await start(client, counter_battle)
    for entity in (s, c, combat): await db_session.refresh(entity)
    await leave_combat_clock(db_session, s, combat)
    await db_session.commit()
    replay = await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)
    assert replay.status_code == 200 and replay.json()['damage'] == 0, replay.text
    assert not replay.json()['pending_save']
    await db_session.refresh(s)
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert c.spell_slots['1st'] == 2 and s.game_state['enemies'][0]['spell_slots']['3rd'] == 1


async def test_pending_cast_blocks_unrelated_commands(client, counter_battle):
    s, c, combat, headers, _ = counter_battle
    await start(client, counter_battle)
    for path, body in [('end-turn', {'request_id': str(uuid4()), 'combat_id': combat.id,
            'expected_turn_token': f'1:0:{c.id}'}), ('action', {'action_text': 'dodge'}),
            ('move', {'entity_id': c.id, 'to_x': 4, 'to_y': 5})]:
        response = await client.post(f'/game/combat/{s.id}/{path}', headers=headers, json=body)
        assert response.status_code == 409, (path, response.text)


async def test_controller_handoff_and_private_projection(client, db_session, counter_battle, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, combat, headers, _ = counter_battle
    guest = User(id=str(uuid4()), username='instant-controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host_seat = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host', last_seen_at=datetime.utcnow())
    guest_seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host_seat, guest_seat])
    await db_session.commit()
    await start(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    for entity in (s, c, combat): await db_session.refresh(entity)
    set_character_control(s, c, user_id=guest.id)
    host_seat.character_id, guest_seat.character_id = None, c.id
    await db_session.commit()
    payload = choice(c, combat, saved)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    snapshot = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert saved['pending_reaction_id'] not in str(snapshot)
    assert 'instant_counter_windows' not in str(snapshot) and 'cast_state' not in str(snapshot)
    assert (await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)).status_code == 403
    result = await react(client, s, guest_headers, payload)
    assert result['damage'] > 0
    assert (await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)).status_code == 403
    assert await react(client, s, guest_headers, payload) == result


@pytest.mark.parametrize('never', [False, True])
async def test_ai_control_handoff_continues_original_cast(client, db_session, counter_battle, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, c, combat, headers, _ = counter_battle
    _, route, root = await start(client, counter_battle)
    for entity in (s, c, combat): await db_session.refresh(entity)
    if never: c.class_resources = {**(c.class_resources or {}), 'counterspell_policy': 'never'}
    set_character_control(s, c, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert c.spell_slots['3rd'] == (2 if never else 1)
    assert (s.game_state['enemies'][0]['hp_current'] < 100) == (not never)


@pytest.mark.parametrize('counter', [False, True])
async def test_same_side_human_can_counter_without_ai_forcing_it(client, db_session, counter_battle, counter):
    from tests.integration.test_mending_targets import companion
    from services.character_control_service import set_character_control
    s, c, combat, headers, _ = counter_battle
    peer = await companion(db_session, s, c)
    peer.char_class, peer.level = 'Wizard', 7
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    peer.spell_slots = {'3rd': 1}
    s.game_state = {**s.game_state, 'companion_ids': [peer.id],
        'enemies': [{**s.game_state['enemies'][0], 'known_spells': [], 'prepared_spells': []}]}
    set_character_control(s, peer, user_id=s.user_id)
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    _, route, root = await start(client, counter_battle)
    first = await prompt(client, s, peer, headers)
    assert first['caster_id'] == c.id
    answer = await react(client, s, headers, choice(peer, combat, first, 'counterspell' if counter else 'decline'))
    if counter:
        second = await prompt(client, s, c, headers)
        assert second['caster_id'] == peer.id
        answer = await react(client, s, headers, choice(c, combat, second, 'decline'))
    assert (answer['damage'] == 0) == counter
    await db_session.refresh(peer)
    assert peer.spell_slots['3rd'] == int(not counter)


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_whole_ray_cast_is_countered_before_first_damage(client, db_session, counter_battle, reply):
    s, c, combat, headers, body = counter_battle
    body.update(spell_name='灼热射线', spell_level=2)
    await start(client, counter_battle)
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['hp_current'] == 100
    result = await react(client, s, headers, choice(c, combat, await prompt(client, s, c, headers), reply))
    if reply == 'counterspell':
        assert len(result['dice_result']['rays']) == 3 and result['damage'] > 0
    else:
        assert result['damage'] == 0 and result['dice_result']['counterspelled']
    await db_session.refresh(c)
    await db_session.refresh(s)
    assert c.spell_slots['2nd'] == 1 and s.game_state['enemies'][0]['spell_slots']['3rd'] == 1


async def test_counter_completion_then_shield_continues_original_receipt(client, db_session, counter_battle):
    from tests.integration.test_scorching_ray import ward
    s, c, combat, headers, body = counter_battle
    target = await ward(db_session, counter_battle, 'Shield target')
    body['target_ids'] = [target.id]
    _, route, root = await start(client, counter_battle)
    first = await prompt(client, s, c, headers)
    counter = choice(c, combat, first)
    intermediate = await react(client, s, headers, counter)
    assert intermediate['pending_defense'] and intermediate['pending_save']
    public = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert 'hit_resolution' not in str(public) and 'cast_state' not in str(public)
    shield = public['turn_states'][target.id]['pending_attack_reaction']
    result = await react(client, s, headers, {'character_id': target.id, 'combat_id': combat.id,
        'reaction_type': 'shield', 'target_id': c.id, 'pending_reaction_id': shield['pending_reaction_id']})
    assert result['damage'] == 0 and result['reaction_effect']['spell_blocked']
    final = await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)
    assert not final.json()['pending_save'] and final.json()['damage'] == 0
    replay = await react(client, s, headers, counter)
    assert not replay['pending_save'] and not replay.get('pending_defense') and replay['damage'] == 0
    assert not replay['turn_state'].get('pending_spell')
    for entity in (c, target, s): await db_session.refresh(entity)
    assert target.hp_current == 100 and target.spell_slots['1st'] == 2
    assert c.spell_slots['1st'] == 2 and c.spell_slots['3rd'] == 1
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1


async def test_counter_completion_then_indomitable_uses_saved_spell(client, db_session, counter_battle, combat_server_dice):
    from tests.integration.test_scorching_ray import ward
    from services.character_control_service import set_character_control
    s, c, combat, headers, body = counter_battle
    target = await ward(db_session, counter_battle, 'Save target')
    target.char_class, target.level = 'Fighter', 9
    target.known_spells, target.class_resources = [], {'indomitable_remaining': 1}
    set_character_control(s, target, user_id=s.user_id)
    c.known_spells = c.prepared_spells = ['Blindness/Deafness', 'Counterspell']
    body.update(spell_name='失明/耳聋', spell_level=2, target_ids=[target.id])
    await db_session.commit()
    combat_server_dice(d20=[2, 20], damage=[3])
    _, route, root = await start(client, counter_battle)
    counter = choice(c, combat, await prompt(client, s, c, headers))
    intermediate = await react(client, s, headers, counter)
    assert intermediate['pending_save']
    public = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    saved = public['turn_states'][target.id]['pending_indomitable']
    result = await react(client, s, headers, {'character_id': target.id, 'combat_id': combat.id,
        'reaction_type': 'indomitable', 'pending_reaction_id': saved['pending_reaction_id']})
    assert not result['pending_save']
    await db_session.refresh(target)
    assert 'blinded' not in (target.conditions or []) and target.class_resources['indomitable_remaining'] == 0
    final = await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)
    assert not final.json()['pending_save']
    replay = await react(client, s, headers, counter)
    assert not replay['pending_save'] and not replay['turn_state'].get('pending_spell')


async def test_quickened_spell_cannot_counter_on_own_turn(client, db_session, counter_battle):
    s, c, combat, headers, body = counter_battle
    c.char_class = 'Sorcerer'
    c.derived = calc_derived('Sorcerer', 7, c.ability_scores, None)
    c.class_resources = {'sorcery_points': 4}
    body['metamagic'] = 'quickened'
    await db_session.commit()
    result, _, _ = await start(client, counter_battle)
    assert result['dice_result']['counterspelled'] and result['damage'] == 0
    await db_session.refresh(c)
    await db_session.refresh(combat)
    assert c.class_resources['sorcery_points'] == 2 and c.spell_slots['3rd'] == 2
    assert get_turn_state(combat, c.id)['bonus_action_used'] and not get_turn_state(combat, c.id).get('reaction_used')


async def test_paid_materials_and_new_concentration_are_not_refunded(client, db_session, counter_battle, internal_stoneskin):
    s, c, combat, headers, body = counter_battle
    c.known_spells = c.prepared_spells = ['Stoneskin']
    c.equipment = {'gear': [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}], 'gold': 5}
    c.concentration = 'Bless'
    body.update(spell_name='石皮', spell_level=4, target_ids=[c.id])
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0]['spell_slots'] = {'4th': 1}
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    result, route, root = await start(client, counter_battle)
    assert result['dice_result']['counterspelled']
    await db_session.refresh(c)
    assert c.spell_slots['4th'] == 0 and c.concentration is None
    assert 'stoneskin' not in (c.conditions or []) and c.equipment['gear'][0]['quantity'] == 1
    assert c.equipment['gold'] == 5
    assert (await client.post(f'/game/combat/{s.id}' + route, headers=headers, json=root)).json() == result


async def test_stale_root_can_close_without_erasing_a_new_proposal(client, db_session, counter_battle):
    s, c, combat, headers, _ = counter_battle
    await start(client, counter_battle)
    saved = await prompt(client, s, c, headers)
    await db_session.refresh(combat)
    state = get_turn_state(combat, c.id)
    other = {**state['pending_spell'], 'pending_spell_id': 'replacement-proposal'}
    state['pending_spell'] = other
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    assert not (await prompt(client, s, c, headers))['options']
    result = await react(client, s, headers, choice(c, combat, saved, 'decline'))
    assert result['damage'] == 0
    await db_session.refresh(combat)
    assert get_turn_state(combat, c.id)['pending_spell'] == other


@pytest.mark.parametrize('after', [False, True])
async def test_initial_payment_fault_recovers_one_window(client, db_session, counter_battle, monkeypatch, after):
    import api.combat.spell_rolls as endpoint
    s, c, combat, headers, body = counter_battle
    url = f'/game/combat/{s.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    root = {'pending_spell_id': prepared.json()['pending_spell_id']}
    real_commit = endpoint.commit_revisioned
    async def fail(*args, **kwargs):
        if after: await real_commit(*args, **kwargs)
        raise RuntimeError('injected payment boundary')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(url+'/spell-confirm', headers=headers, json=root)
    await db_session.rollback()
    for entity in (s, c, combat): await db_session.refresh(entity)
    assert c.spell_slots['1st'] == 3 - int(after)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 2 - int(after)
    result = await client.post(url+'/spell-confirm', headers=headers, json=root)
    assert result.status_code == 200 and result.json()['pending_save'], result.text
    again = await client.post(url+'/spell-confirm', headers=headers, json=root)
    assert again.json() == result.json()
    for entity in (s, c): await db_session.refresh(entity)
    assert len(read_gameplay_state(s).adjudication.instant_counter_windows) == 1
    assert c.spell_slots['1st'] == 2 and s.game_state['enemies'][0]['spell_slots']['3rd'] == 1


async def test_counter_receipt_follows_each_ray_choice(client, db_session, counter_battle):
    s, c, combat, headers, body = counter_battle
    body.update(spell_name='灼热射线', spell_level=2, ray_targeting='sequential')
    _, route, root = await start(client, counter_battle)
    counter = choice(c, combat, await prompt(client, s, c, headers))
    await react(client, s, headers, counter)
    url = f'/game/combat/{s.id}'
    for ray in (2, 3):
        public = (await client.get(url, headers=headers)).json()
        pending = public['turn_states'][c.id]['pending_attack_reaction']
        assert pending['trigger'] == 'ray_target_choice' and pending['ray_progress']['current'] == ray
        reply = {'character_id': c.id, 'combat_id': combat.id,
            'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'ray_target',
            'target_id': body['target_ids'][0]}
        result = await react(client, s, headers, reply)
        replay = await react(client, s, headers, counter)
        assert replay['damage'] == result['damage']
        if ray == 2:
            assert replay['reaction_prompt']['ray_progress']['current'] == 3
            assert len(replay['reaction_prompt']['ray_results']) == 2
        else:
            assert len(replay['dice_result']['rays']) == 3
    assert not replay.get('pending_save') and not replay.get('pending_movement')
    assert not replay['turn_state'].get('pending_spell')
    original = (await client.post(url + route, headers=headers, json=root)).json()
    assert replay['damage'] == original['damage']
    await db_session.refresh(c)
    assert c.spell_slots['2nd'] == 1 and c.spell_slots['3rd'] == 1


async def test_counter_receipt_cannot_resurrect_evicted_cast(client, db_session, counter_battle):
    from services.gameplay_domain import write_gameplay_state
    s, c, combat, headers, _ = counter_battle
    _, _, root = await start(client, counter_battle)
    counter = choice(c, combat, await prompt(client, s, c, headers))
    await react(client, s, headers, counter)
    for entity in (s, c): await db_session.refresh(entity)
    original_slots, original_hp = dict(c.spell_slots), s.game_state['enemies'][0]['hp_current']
    state = read_gameplay_state(s)
    state.adjudication.combat_commands[f"spell-confirm:{root['pending_spell_id']}"].response = None
    write_gameplay_state(s, state)
    await db_session.commit()
    replay = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=counter)
    assert replay.status_code == 409 and '过期' in replay.text
    for entity in (s, c): await db_session.refresh(entity)
    assert c.spell_slots == original_slots and s.game_state['enemies'][0]['hp_current'] == original_hp
