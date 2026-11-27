"""Each next ray is chosen from current state before its own dice are rolled."""
from copy import deepcopy
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_scorching_ray import prepare
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration


def choice(actor, combat, p, kind, target=None):
    return {'character_id': actor.id, 'combat_id': combat.id, 'pending_reaction_id': p['pending_reaction_id'],
        'reaction_type': kind, 'target_id': target}


async def begin(client, db, battle, turn_intent, *, ready=False):
    session, caster, combat, headers, body, ward = battle
    ward.known_spells = []
    caster.known_spells, caster.spell_slots = ['Scorching Ray'], {'2nd': 2}
    await db.commit()
    url = f'/game/combat/{session.id}'
    if ready:
        _, root, _ = await prepare(client, db, battle, turn_intent, kind='character', ray_targeting='sequential')
        response = await post_with_ready_release(client, url, '/move', headers=headers, json=root)
        endpoint = '/move'
    else:
        body.update(spell_name='灼热射线', spell_level=2, target_ids=[ward.id], ray_targeting='sequential')
        rolled = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert rolled.status_code == 200, rolled.text
        root = {'pending_spell_id': rolled.json()['pending_spell_id']}
        response = await client.post(url + '/spell-confirm', headers=headers, json=root)
        endpoint = '/spell-confirm'
    assert response.status_code == 200, response.text
    return url, root, endpoint, response.json()


async def prompt(client, url, headers, caster):
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_cast_state' not in str(snapshot) and 'ray_sequence' not in str(snapshot)
    p = snapshot['turn_states'][caster.id]['pending_attack_reaction']
    assert p['trigger'] == 'ray_target_choice'
    return p


@pytest.mark.parametrize('ready', [False, True])
@pytest.mark.parametrize('miss', [False, True])
async def test_select_each_remaining_target_then_stop_without_new_cost(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, ready, miss):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[1 if miss else 15], damage=[5])
    url, root, endpoint, waiting = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    p = await prompt(client, url, headers, caster)
    assert p['ray_progress'] == {'current': 2, 'total': 3}
    assert len(p['ray_results']) == 1
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    assert ward.hp_current == (100 if miss else 90) and caster.spell_slots['2nd'] == 1
    first = {**choice(caster, combat, p, 'ray_target'), 'target_id': 'target'}
    combat_server_dice(d20=[15], damage=[5])
    second = await client.post(url + '/reaction', headers=headers, json=first)
    assert second.status_code == 200, second.text
    if ready:
        assert second.json()['target_new_hp'] == 90
        assert second.json()['target_state']['target_id'] == 'target'
    p = await prompt(client, url, headers, caster)
    assert p['ray_progress']['current'] == 3 and len(p['ray_results']) == 2
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 90
    done = await client.post(url + '/reaction', headers=headers, json={**choice(caster, combat, p, 'decline'), 'target_id': None})
    assert done.status_code == 200 and not done.json().get('pending_save') and not done.json().get('pending_movement'), done.text
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.spell_slots['2nd'] == 1 and ward.hp_current == (100 if miss else 90)
    replay = await client.post(url + endpoint, headers=headers, json=root)
    assert replay.status_code == 200 and not replay.json().get('pending_save') and not replay.json().get('pending_movement')
    old = await client.post(url + '/reaction', headers=headers, json=first)
    assert old.status_code == 200 and not old.json().get('pending_save') and not old.json().get('pending_movement')


@pytest.mark.parametrize('ready', [False, True])
@pytest.mark.parametrize('defense', ['shield', 'hellish_rebuke'])
async def test_chosen_ray_finishes_defenses_before_next_target(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, ready, defense):
    from tests.integration.test_spell_hit_shield import choice as defensive_choice
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, root, endpoint, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    await db_session.refresh(ward)
    ward.known_spells = ['Shield' if defense == 'shield' else 'Hellish Rebuke']
    await db_session.commit()
    second = choice(caster, combat, await prompt(client, url, headers, caster), 'ray_target', ward.id)
    combat_server_dice(d20=[10 if defense == 'shield' else 15], damage=[5])
    wait = await client.post(url + '/reaction', headers=headers, json=second)
    assert wait.status_code == 200, wait.text
    snapshot = (await client.get(url, headers=headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert 'ray_target_choice' not in str(snapshot['turn_states'][caster.id].get('pending_attack_reaction'))
    reaction = defensive_choice(ward, combat, p, defense)
    result = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert result.status_code == 200, result.text
    p = await prompt(client, url, headers, caster)
    assert p['ray_progress']['current'] == 3 and len(p['ray_results']) == 2
    combat_server_dice(d20=[15], damage=[5])
    done = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, 'ray_target', 'target'))
    assert done.status_code == 200 and not done.json().get('pending_save') and not done.json().get('pending_movement'), done.text
    for obj in (caster, ward, session, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == (90 if defense == 'shield' else 80) and ward.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 90 and caster.spell_slots['2nd'] == 1
    assert bool(combat.turn_states[caster.id]['reaction_used']) == ready
    old = (await client.post(url + '/reaction', headers=headers, json=second)).json()
    assert not old.get('pending_defense') and not old.get('pending_save') and not old.get('pending_movement')
    assert old['remaining_slots']['2nd'] == 1
    original = (await client.post(url + endpoint, headers=headers, json=root)).json()
    assert not original.get('pending_save') and not original.get('pending_movement')


@pytest.mark.parametrize('ready', [False, True])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_target_choice_commit_fault_and_concurrent_retry(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, ready, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    request = choice(caster, combat, await prompt(client, url, headers, caster), 'ray_target', 'target')
    if ready:
        import services.state_revision_service as revisions
    else:
        import services.combat_ray_target_service as revisions
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray target commit failed')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray target commit failed'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(revisions, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (90 if after_commit else 100)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert session.game_state['enemies'][0]['hp_current'] == ward.hp_current == 90
    assert (await client.post(url + '/reaction', headers=headers, json={**request, 'target_id': ward.id})).status_code == 409
    p = await prompt(client, url, headers, caster)
    done = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, 'decline'))
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text


@pytest.mark.parametrize('ready', [False, True])
async def test_stale_or_foreign_target_never_rolls_or_loses_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, ready):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    p = await prompt(client, url, headers, caster)
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 70, 'y': 70}, 'foreign': {'x': 5, 'y': 5}}
    await db_session.commit()
    for target in ('target', 'foreign'):
        rejected = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, 'ray_target', target))
        assert rejected.status_code == 409, rejected.text
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert session.game_state['enemies'][0]['hp_current'] == 100 and ward.hp_current == 90
    refreshed = await prompt(client, url, headers, caster)
    assert refreshed['pending_reaction_id'] == p['pending_reaction_id']
    assert all(o['target_id'] not in {'target', 'foreign'} for o in refreshed['options'])
    done = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, 'decline'))
    assert done.status_code == 200, done.text


@pytest.mark.parametrize('ready', [False, True])
async def test_target_choice_follows_operator_and_private_ws(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, ready):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    for obj in (session, caster):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ray-target-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, caster, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=ward.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=caster.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    request = choice(caster, combat, await prompt(client, url, guest_headers, caster), 'ray_target', 'target')
    assert (await client.post(url + '/reaction', headers=host, json=request)).status_code == 403
    waiting = await client.post(url + '/reaction', headers=guest_headers, json=request)
    assert waiting.status_code == 200, waiting.text
    third = choice(caster, combat, await prompt(client, url, guest_headers, caster), 'ray_target', 'target')
    await db_session.refresh(session)
    set_character_control(session, caster, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=third)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=third)
    assert done.status_code == 200 and not done.json().get('pending_save') and not done.json().get('pending_movement'), done.text
    assert sent.await_count
    for call in sent.await_args_list:
        assert all(private not in str(call.args[2]) for private in ('ray_cast_state', 'ray_sequence', 'pending_ready_spell_hit'))
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 80


@pytest.mark.parametrize('root_kind,reenter', [('normal', False), ('normal', True), ('maneuver', False)])
async def test_next_target_returns_to_nested_movement(client, db_session, maneuver_battle,
        combat_server_dice, root_kind, reenter):
    from models import Character
    from tests.integration.test_ready_move_defenses import setup_chain
    from services.combat_move_continuation_service import PENDING_MOVE
    session, combat, _, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, source, _, _, _ = await setup_chain(client, db_session, maneuver_battle,
        root_kind=root_kind, caster_kind='character', missile=True, reenter=reenter)
    ward.known_spells = []
    caster = await db_session.get(Character, source)
    from services.combat_ready_action_service import build_ready_spell_payload
    ts = deepcopy(combat.turn_states)
    ts[source]['ready_action'] = {
        **build_ready_spell_payload(actor_id=source, actor_name=caster.name, target_id=ward.id,
            target_name=ward.name, spell_name='灼热射线', spell_level=2,
            slot_already_consumed=True, slot_key='2nd', slots_remaining=1),
        'character_level': 5, 'ray_targeting': 'sequential',
    }
    combat.turn_states = ts
    caster.known_spells, caster.spell_slots, caster.concentration = ['Scorching Ray'], {'2nd': 1}, '准备法术: 灼热射线'
    from services.character_control_service import set_character_control
    set_character_control(session, caster, user_id=session.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    choices = []
    for _ in range(2):
        request = choice(caster, combat, await prompt(client, url, headers, caster), 'ray_target', ward.id)
        choices.append(request)
        done = await client.post(url + '/reaction', headers=headers, json=request)
        assert done.status_code == 200, done.text
    assert not done.json()['pending_movement']
    root = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert root['entity_positions'] == done.json()['entity_positions'] and not root['pending_movement']
    for request in choices:
        old = (await client.post(url + '/reaction', headers=headers, json=request)).json()
        assert not old.get('pending_movement') and not old.get('pending_save')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 82 and all(not ts.get(PENDING_MOVE) for ts in combat.turn_states.values())


@pytest.mark.parametrize('ready', [False, True])
async def test_incapacitated_caster_can_end_paid_selection(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, ready):
    _, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    await db_session.refresh(caster)
    caster.conditions = ['incapacitated']
    await db_session.commit()
    p = await prompt(client, url, headers, caster)
    assert p['options'] == []
    forbidden = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, 'ray_target', ward.id))
    assert forbidden.status_code == 409
    done = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, 'decline'))
    assert done.status_code == 200 and not done.json().get('pending_movement') and not done.json().get('pending_save'), done.text
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.spell_slots['2nd'] == 1 and ward.hp_current == 90


@pytest.mark.parametrize('ready', [False, True])
async def test_last_enemy_death_finishes_after_remaining_rays_stop(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, ready):
    session, caster, combat, headers, _, _ = shield_battle
    game = deepcopy(session.game_state)
    game['enemies'][0]['hp_current'] = 5
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url, root, endpoint, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    second = choice(caster, combat, await prompt(client, url, headers, caster), 'ray_target', 'target')
    killed = await client.post(url + '/reaction', headers=headers, json=second)
    assert killed.status_code == 200 and not killed.json().get('combat_over'), killed.text
    third = await prompt(client, url, headers, caster)
    assert all(option['target_id'] != 'target' for option in third['options'])
    stop = choice(caster, combat, third, 'decline')
    done = await client.post(url + '/reaction', headers=headers, json=stop)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert not done.json().get('pending_movement') and not done.json().get('pending_save')
    for path, body in [(endpoint, root), ('/reaction', second), ('/reaction', stop)]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
    await db_session.refresh(caster)
    assert caster.spell_slots['2nd'] == 1


@pytest.mark.parametrize('ready', [False, True])
async def test_ai_driver_can_finish_handed_over_target_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, ready):
    from services.character_control_service import set_character_control
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _ = await begin(client, db_session, shield_battle, combat_turn_intent, ready=ready)
    await db_session.refresh(session)
    set_character_control(session, caster, user_id=None)
    await db_session.commit()
    selection = choice(caster, combat, await prompt(client, url, headers, caster), 'ray_target', ward.id)
    done = await client.post(url + '/reaction', headers=headers, json=selection)
    assert done.status_code == 200 and not done.json().get('pending_save') and not done.json().get('pending_movement'), done.text
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert ward.hp_current == 70 and caster.spell_slots['2nd'] == 1


@pytest.mark.parametrize('ready', [False, True])
async def test_ray_mode_on_other_spell_rejected_before_cost(client, db_session, shield_battle, ready):
    session, caster, combat, headers, body, ward = shield_battle
    before = deepcopy(caster.spell_slots), caster.concentration, deepcopy(combat.turn_states)
    request = ({'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': '电击抓握', 'spell_level': 0,
        'expected_turn_token': f'1:0:{caster.id}'} if ready else body)
    request = {**request, 'ray_targeting': 'sequential'}
    response = await client.post(f'/game/combat/{session.id}' + ('/ready-action' if ready else '/spell-roll'),
        headers=headers, json=request)
    assert response.status_code == 400, response.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert (caster.spell_slots, caster.concentration, combat.turn_states) == before
