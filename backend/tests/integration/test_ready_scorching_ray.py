"""Readied rays release once and return to their original movement parent."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_spell_hit_service import FRAME
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, turn_intent, *, kind='character', level=2, ray_targeting=None):
    session, caster, combat, headers, _, ward = battle
    from services.dnd_rules import calc_derived
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    caster.level = 18
    caster.derived = calc_derived('Fighter', 18, caster.ability_scores, 'Eldritch Knight')
    caster.known_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2, '3rd': 2, '4th': 2}
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    url = f'/game/combat/{session.id}'
    await db.commit()
    if kind == 'character':
        response = await client.post(url + '/ready-action', headers=headers, json={
            'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
            'trigger': 'target_moves', 'spell_name': '灼热射线', 'spell_level': level,
            'expected_turn_token': f'1:0:{caster.id}',
            **({'ray_targeting': ray_targeting} if ray_targeting else {})})
        assert response.status_code == 200, response.text
        response = await client.post(url + '/end-turn', headers=headers, json=await turn_intent(session.id))
        assert response.status_code == 200, response.text
        source = caster.id
    else:
        # Exercise restored enemy Ready data; NPC declaration has no public API.
        slot = {2: '2nd', 3: '3rd', 4: '4th'}[level]
        enemy = {'id': 'target', 'name': 'Prepared mage', 'hp_current': 100, 'level': 18,
            'known_spells': ['灼热射线'], 'spell_slots': {slot: 1},
            'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 6, 'spell_save_dc': 14},
            'conditions': [], 'concentration': build_ready_spell_concentration_name('灼热射线')}
        ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'], target_id=ward.id,
            target_name=ward.name, spell_name='灼热射线', spell_level=level,
            slot_already_consumed=True, slot_key=slot, slots_remaining=1)
        ready['character_level'] = 18
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.current_turn_index = 1
        combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
        await db.commit()
        source = 'target'
    for item in (session, caster, combat, ward):
        await db.refresh(item)
    return url, {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}, source


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('level', [2, 3, 4])
async def test_ready_releases_all_rays_without_another_action_or_slot(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, level):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent, kind=kind, level=level)
    ward.known_spells = []
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_movement']
    result = done.json()['ready_action_results'][0]
    rays = result['dice_detail']['rays']
    assert len(rays) == level + 1 and result['damage'] == (level + 1) * 6
    assert all(r['target_id'] == ward.id for r in rays)
    assert result['target_results'][0]['damage'] == (level + 1) * 6
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == done.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    slot = {2: '2nd', 3: '3rd', 4: '4th'}[level]
    resource = caster if kind == 'character' else session.game_state['enemies'][0]
    assert (caster.spell_slots if kind == 'character' else resource['spell_slots'])[slot] == 1
    assert (caster.concentration if kind == 'character' else resource['concentration']) is None
    assert combat.turn_states[source]['reaction_used'] and not combat.turn_states[source].get('war_magic_ready')
    assert not combat.turn_states[source].get('pending_spell') and FRAME not in combat.turn_states[source]
    assert PENDING_MOVE not in combat.turn_states[ward.id]


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['shield', 'decline_then_shield', 'critical', 'miss_then_shield'])
async def test_ray_shield_wait_resumes_same_release_and_updates_old_receipts(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    combat_server_dice(d20=[1, 10, 10] if mode == 'miss_then_shield' else [20] if mode == 'critical' else [10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_movement'] and FRAME not in str(waiting.json())
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_sequence' not in str(snapshot) and FRAME not in str(snapshot)
    request = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'],
        'decline' if mode == 'decline_then_shield' else 'shield')
    first = deepcopy(request)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    done = a.json()
    if mode == 'decline_then_shield':
        assert done['pending_movement'] and done['pending_defense'] and done['damage'] == 6
        snapshot = (await client.get(url, headers=headers)).json()
        request = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
        result = await client.post(url + '/reaction', headers=headers, json=request)
        assert result.status_code == 200, result.text
        done = result.json()
        replay = (await client.post(url + '/reaction', headers=headers, json=first)).json()
        assert not replay['pending_defense'] and not replay['pending_movement']
        assert replay['damage'] == done['damage'] and replay['dice_result']['dice']['rays'] == done['dice_result']['dice']['rays']
    assert not done['pending_movement'] and not done['pending_defense']
    expected = 36 if mode == 'critical' else 6 if mode == 'decline_then_shield' else 0
    assert done['damage'] == expected
    moved = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert moved == done['movement_result'] and moved['movement_used'] == 1
    assert len(moved['ready_action_results']) == 1
    rays = moved['ready_action_results'][0]['dice_detail']['rays']
    assert len(rays) == 3 and sum(r['damage'] for r in rays) == expected
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - expected and ward.spell_slots['1st'] == 2
    assert (caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1
    assert FRAME not in combat.turn_states[source] and not combat.turn_states[source].get('pending_spell')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_silence_after_declaration_does_not_recast_the_held_spell(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    session, caster, _, headers, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    ward.known_spells = []
    if kind == 'character':
        caster.conditions = ['silenced']
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['conditions'] = ['silenced']
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()['ready_action_results'][0]['damage'] == 18


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_second_choice_commit_fault_preserves_completed_first_ray(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, kind, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    first = choice(ward, combat, waiting.json()['reaction_prompt'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=first)
    assert waiting.status_code == 200 and waiting.json()['damage'] == 6, waiting.text
    second = choice(ward, combat, waiting.json()['reaction_prompt'])
    import services.state_revision_service as move
    commit = move.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ready ray commit fault')
    monkeypatch.setattr(move, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ready ray commit fault'):
        await client.post(url + '/reaction', headers=headers, json=second)
    monkeypatch.setattr(move, 'commit_revisioned', commit)
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200 and done.json()['damage'] == 6, done.text
    old = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not old['pending_movement'] and not old['pending_defense'] and old['damage'] == 6
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert ward.hp_current == 94 and ward.spell_slots['1st'] == 2
    assert (caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1
    assert FRAME not in combat.turn_states[source]


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['concentration_lost', 'wall', 'continue_hazard', 'downed_stop'])
async def test_release_validity_and_remaining_movement(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await prepare(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    ward.known_spells = []
    if mode == 'concentration_lost':
        if kind == 'character':
            caster.concentration = None
        else:
            enemies = deepcopy(session.game_state['enemies'])
            enemies[0]['concentration'] = None
            session.game_state = {**session.game_state, 'enemies': enemies}
    if mode == 'wall':
        # Both potential casters are west of the wall; the target's move remains legal.
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 4, 'y': 5}}
        combat.grid_data = {'6_5': {'type': 'wall'}}
    if mode in {'continue_hazard', 'downed_stop'}:
        body['to_x'] = 6
        combat.grid_data = {'6_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    if mode == 'downed_stop': ward.hp_current = 1
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    if mode in {'concentration_lost', 'wall'}:
        assert ward.hp_current == 100
    elif mode == 'continue_hazard':
        assert ward.hp_current == 79 and result.json()['x'] == 6 and result.json()['movement_used'] == 2
    else:
        assert ward.hp_current == 0 and result.json()['x'] == 7 and result.json()['movement_used'] == 1
    resource = session.game_state['enemies'][0] if kind == 'enemy' else None
    assert (resource['spell_slots'] if resource else caster.spell_slots)['2nd'] == 1
    assert (resource['concentration'] if resource else caster.concentration) is None
    assert 'ready_action' not in combat.turn_states[source]


async def test_multiplayer_mover_handoff_between_rays_preserves_original_move(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, sample_user, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, body, _ = await prepare(client, db_session, shield_battle, combat_turn_intent)
    guest = User(id=str(uuid4()), username='ready-ray-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=guest_headers, ready_headers=host, json=body)
    assert waiting.status_code == 200, waiting.text
    one = choice(ward, combat, waiting.json()['reaction_prompt'], 'decline')
    assert (await client.post(url + '/reaction', headers=host, json=one)).status_code == 403
    waiting = await client.post(url + '/reaction', headers=guest_headers, json=one)
    assert waiting.status_code == 200 and waiting.json()['damage'] == 6, waiting.text
    two = choice(ward, combat, waiting.json()['reaction_prompt'])
    host_snapshot = (await client.get(url, headers=host)).json()
    assert 'ray_sequence' not in str(host_snapshot) and 'pending_attack_reaction' not in str(host_snapshot)
    assert all('ray_sequence' not in str(call.args[2]) for call in sent.await_args_list)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=two)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=two)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/move', headers=host, json=body)).json() == done.json()['movement_result']


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('root_kind,reenter', [('normal', False), ('normal', True), ('maneuver', False)])
@pytest.mark.parametrize('defense', ['shield', 'absorb_elements'])
async def test_multiple_ray_choices_restore_nested_ready_movement(client, db_session, maneuver_battle,
        combat_server_dice, kind, root_kind, reenter, defense):
    from models import Character
    from tests.integration.test_ready_move_defenses import setup_chain
    session, combat, _, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, source, _, _, _ = await setup_chain(client, db_session, maneuver_battle,
        root_kind=root_kind, caster_kind=kind, missile=True, reenter=reenter)
    if defense == 'absorb_elements':
        ward.known_spells = ['Absorb Elements']
    state = deepcopy(combat.turn_states[source])
    from services.combat_spell_reference_service import execution_identity_fields
    # This fixture replaces the whole declared spell, including its pinned identity.
    state['ready_action'].update(spell_name='灼热射线', spell_level=2, slot_key='2nd', slots_remaining=1,
        concentration_spell_name='准备法术: 灼热射线', **execution_identity_fields('灼热射线'))
    combat.turn_states = {**combat.turn_states, source: state}
    if kind == 'character':
        actor = await db_session.get(Character, source)
        actor.known_spells, actor.spell_slots, actor.concentration = ['Scorching Ray'], {'2nd': 1}, '准备法术: 灼热射线'
    else:
        enemies = deepcopy(session.game_state['enemies'])
        actor = next(e for e in enemies if e['id'] == source)
        actor.update(known_spells=['灼热射线'], spell_slots={'2nd': 1}, concentration='准备法术: 灼热射线')
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    first = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'decline')
    pending = await client.post(url + '/reaction', headers=headers, json=first)
    assert pending.status_code == 200 and pending.json()['damage'] == 6, pending.text
    snapshot = (await client.get(url, headers=headers)).json()
    second = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], defense)
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    old = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    total = 12 if defense == 'absorb_elements' else 6
    assert not old['pending_movement'] and not old['pending_defense'] and old['damage'] == total
    root = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not root['pending_movement'] and root['entity_positions'] == done.json()['entity_positions']
    assert all(private not in str(done.json()) for private in ('ray_sequence', 'outer_frames', FRAME, PENDING_MOVE))
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - total and ward.spell_slots['1st'] == 2
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('defense', ['shield', 'absorb_elements'])
async def test_ai_mover_continues_saved_attack_after_readied_rays(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, defense):
    from tests.ready_trigger_helpers import release_saved_ready
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    session, caster, combat, headers, _, ward = shield_battle
    if defense == 'absorb_elements':
        ward.known_spells = ['Absorb Elements']
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 1, 'y': 1}, 'target': {'x': 5, 'y': 5}}
    await db_session.commit()
    url, _, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': 'target', 'reason': 'fixed', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[10], damage=[3])
    request = {'expected_turn_token': f'1:1:{ward.id}'}
    result = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    await release_saved_ready(client, url, headers)
    snapshot = (await client.get(url, headers=headers)).json()
    first = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=first)
    assert waiting.status_code == 200 and waiting.json()['damage'] == 6, waiting.text
    second = choice(ward, combat, waiting.json()['reaction_prompt'], defense)
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id]['ai_attack_continuation']['movement']['completed']
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    final = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert final.status_code == 200, final.text
    assert decision.await_count == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_declaration_retry_does_not_spend_another_slot_or_replace_the_hold(client, db_session,
        shield_battle, monkeypatch, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    caster.known_spells, caster.spell_slots = ['Scorching Ray'], {'2nd': 2}
    await db_session.commit()
    url = f'/game/combat/{session.id}/ready-action'
    request = {'entity_id': caster.id, 'target_id': ward.id, 'action_type': 'spell',
        'spell_name': '灼热射线', 'spell_level': 2, 'trigger': 'target_moves',
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{caster.id}', 'request_id': str(uuid4())}
    import api.combat.ready_actions as endpoint
    commit = endpoint.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('ready declaration connection lost')
    monkeypatch.setattr(endpoint, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ready declaration connection lost'):
        await client.post(url, headers=headers, json=request)
    monkeypatch.setattr(endpoint, 'commit_revisioned', commit)
    one, two = await asyncio.gather(*(client.post(url, headers=headers, json=request) for _ in range(2)))
    assert one.status_code == two.status_code == 200 and one.json() == two.json(), (one.text, two.text)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots['2nd'] == 1 and caster.concentration == '准备法术: 灼热射线'
    assert combat.turn_states[caster.id]['ready_action']['spell_name'] == '灼热射线'


async def test_unreleased_rays_expire_on_next_own_turn_without_refund(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch):
    from services import ai_combat_agent
    session, caster, combat, headers, _, ward = shield_battle
    url, _, _ = await prepare(client, db_session, shield_battle, combat_turn_intent)
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'reason': 'fixed test', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    result = await client.post(url + '/ai-turn', headers=headers,
        json={'expected_turn_token': f'1:1:{ward.id}'})
    assert result.status_code == 200, result.text
    result = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:2:target'})
    assert result.status_code == 200, result.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert combat.current_turn_index == 0 and combat.round_number == 2
    assert caster.spell_slots['2nd'] == 1 and caster.concentration is None
    assert not combat.turn_states[caster.id].get('ready_action')
