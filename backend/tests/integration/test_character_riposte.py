"""A missed player Ready triggers another player's Riposte and saved damage checks."""
import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import choice

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, dice, mode='hit'):
    session, hero, attacker, combat, body, host, guest = fixture
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['riposte'], 'temporary_hp': 0,
        'armor_of_agathys_active': False}
    attacker.known_spells, attacker.spell_slots = ['Shield', 'Absorb Elements'], {'1st': 2}
    attacker.concentration = 'Bless' if mode in {'target_save', 'target_decline', 'both_target_first', 'both_actor_first'} else None
    hero.concentration = 'Bless' if mode in {'retaliation_save', 'both_target_first', 'both_actor_first'} else None
    if mode in {'retaliation_save', 'both_target_first', 'both_actor_first', 'actor_downed', 'immune_retaliation'}:
        attacker.class_resources = {**attacker.class_resources, 'temporary_hp': 5,
            'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    if mode == 'resistance': attacker.derived = {**attacker.derived, 'resistances': ['slashing']}
    if mode in {'immune', 'immune_retaliation'}: attacker.derived = {**attacker.derived, 'immunities': ['slashing']}
    if mode == 'actor_downed': hero.hp_current = 1
    if mode == 'target_downed': attacker.hp_current = 1
    await db.commit()
    dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    response = await post_with_ready_release(client, url, '/move', headers=host, ready_headers=guest, json=body)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first['pending_movement'] and first['reaction_prompt']['trigger'] == 'melee_attack_missed'
    assert first['reaction_prompt']['target_id'] == attacker.id
    return url, first, choice(hero, combat, first['reaction_prompt'], 'decline' if mode == 'decline' else 'riposte')


@pytest.mark.parametrize('mode', ['hit', 'miss', 'decline', 'resistance', 'immune', 'target_save', 'target_decline',
    'retaliation_save', 'both_target_first', 'both_actor_first', 'target_downed', 'actor_downed', 'immune_retaliation'])
async def test_character_riposte_damage_saves_and_original_receipts(client, db_session, cross_ready, combat_server_dice, mode):
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, first, decision = await begin(client, db_session, cross_ready, combat_server_dice, mode)
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).status_code == 403
    assert (await client.post(url + '/reaction', headers=host, json={**decision, 'target_id': 'enemy'})).status_code == 409
    combat_server_dice(d20=[1 if mode == 'miss' else 15, 1, 1], damage=[4, 3])
    response = await client.post(url + '/reaction', headers=host, json=decision)
    assert response.status_code == 200, response.text
    result = response.json()
    assert (await client.post(url + '/reaction', headers=host, json=decision)).json() == result
    saves = []
    if mode in {'both_target_first', 'target_save', 'target_decline'}: saves.append((attacker, guest, host))
    if mode in {'both_actor_first', 'both_target_first', 'retaliation_save'}: saves.append((hero, host, guest))
    if mode == 'both_actor_first': saves.append((attacker, guest, host))
    for index, (reactor, allowed, denied) in enumerate(saves):
        assert result['pending_movement'] and result['pending_save']
        view = (await client.get(url, headers=allowed)).json()
        prompt = view['turn_states'][reactor.id]['pending_indomitable']
        assert 'continuation' not in prompt
        await db_session.refresh(combat)
        private = combat.turn_states[reactor.id]['pending_indomitable']['continuation']['pending_hit']
        assert private['riposte_origin']['actor_id'] == hero.id
        assert private['movement_owner_id'] == hero.id
        other_view = (await client.get(url, headers=denied)).json()
        assert 'pending_indomitable' not in other_view['turn_states'][reactor.id]
        selected = choice(reactor, combat, prompt, 'decline' if mode == 'target_decline' else 'indomitable')
        assert (await client.post(url + '/reaction', headers=denied, json=selected)).status_code == 403
        combat_server_dice(d20=[20], damage=[1])
        saved_response = await client.post(url + '/reaction', headers=allowed, json=selected)
        assert saved_response.status_code == 200, saved_response.text
        result = saved_response.json()
        original = await client.post(url + '/reaction', headers=host, json=decision)
        assert original.status_code == 200, original.text
        assert original.json()['pending_movement'] == (index + 1 < len(saves))
        assert original.json()['pending_save'] == (index + 1 < len(saves))
    assert not result['pending_movement']
    await db_session.refresh(hero)
    await db_session.refresh(attacker)
    await db_session.refresh(combat)
    damage = 0 if mode in {'miss', 'decline', 'immune', 'immune_retaliation'} else 5 if mode == 'resistance' else 10
    buffered = mode in {'retaliation_save', 'both_target_first', 'both_actor_first', 'actor_downed', 'immune_retaliation'}
    assert attacker.hp_current == (0 if mode == 'target_downed' else 30 - max(0, damage - (5 if buffered else 0)))
    assert hero.hp_current == (0 if mode == 'actor_downed' else 25 if buffered else 30)
    assert hero.class_resources['superiority_dice_remaining'] == (4 if mode == 'decline' else 3)
    assert attacker.spell_slots == {'1st': 2}  # Ready already spent this target's reaction.
    assert combat.turn_states[attacker.id]['reaction_used']
    assert PENDING_MOVE not in combat.turn_states[hero.id]
    assert combat.turn_states[hero.id]['movement_used'] == first['movement_used'] == 1
    original = (await client.post(url + '/reaction', headers=host, json=decision)).json()
    assert not original['pending_save'] and not original['pending_movement']
    assert PENDING_MOVE not in str(original)
    if mode != 'decline':
        assert original['reaction_effect']['damage'] == damage
    if saves:
        assert original['target_state']['hp_current'] == attacker.hp_current
        assert original['actor_state']['hp_current'] == hero.hp_current
        if mode != 'retaliation_save':
            assert original['reaction_effect']['incoming_attack']['concentration_check']['broke'] == (mode == 'target_decline')
        if buffered:
            assert not original['reaction_effect']['incoming_attack']['target_state']['retaliation']['concentration_check']['broke']
    moved = (await client.post(url + '/move', headers=host, json=body)).json()
    assert not moved['pending_movement'] and moved['entity_positions'][hero.id] == {'x': 6, 'y': 5}
    assert (await client.post(url + '/move', headers=guest, json=body)).status_code == 403


@pytest.mark.parametrize('phase', ['attack', 'save'])
@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_counterattack_damage_and_child_decision_commit_faults(client, db_session, cross_ready, combat_server_dice, monkeypatch, phase, stage):
    from services import state_revision_service
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, first, original_decision = await begin(client, db_session, cross_ready, combat_server_dice, 'target_save')
    combat_server_dice(d20=[15, 1], damage=[4, 3])
    decision, headers = original_decision, host
    if phase == 'save':
        initial = await client.post(url + '/reaction', headers=host, json=decision)
        assert initial.status_code == 200, initial.text
        prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]['pending_indomitable']
        decision, headers = choice(attacker, combat, prompt, 'indomitable'), guest
        combat_server_dice(d20=[20], damage=[1])
    original = state_revision_service.commit_revisioned
    async def fault(db, current_session, **kwargs):
        if stage == 'after_commit': await original(db, current_session, **kwargs)
        raise RuntimeError('character riposte commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='character riposte commit fault'):
        await client.post(url + '/reaction', headers=headers, json=decision)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(attacker)
    assert hero.class_resources['superiority_dice_remaining'] == (4 if phase == 'attack' and stage == 'before_commit' else 3)
    assert attacker.hp_current == (30 if phase == 'attack' and stage == 'before_commit' else 20)
    if phase == 'attack': combat_server_dice(d20=[15, 1], damage=[4, 3])
    recovered = await client.post(url + '/reaction', headers=headers, json=decision)
    assert recovered.status_code == 200, recovered.text
    assert (await client.post(url + '/reaction', headers=headers, json=decision)).json() == recovered.json()
    if phase == 'attack':
        prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[1])
        completed = await client.post(url + '/reaction', headers=guest, json=choice(attacker, combat, prompt, 'indomitable'))
        assert completed.status_code == 200, completed.text
    await db_session.refresh(attacker)
    assert attacker.hp_current == 20 and attacker.class_resources['indomitable_remaining'] == 0
    original_result = await client.post(url + '/reaction', headers=host, json=original_decision)
    assert original_result.status_code == 200, original_result.text
    assert not original_result.json()['pending_movement'] and not original_result.json()['pending_save']
    assert not (await client.post(url + '/move', headers=host, json=body)).json()['pending_movement']


@pytest.mark.parametrize('transfer', ['actor', 'target'])
async def test_riposte_child_and_original_receipt_follow_current_controllers(client, db_session, cross_ready, combat_server_dice, transfer):
    from services.character_control_service import set_character_control
    session, hero, attacker, combat, body, host, guest = cross_ready
    url, _, original = await begin(client, db_session, cross_ready, combat_server_dice, 'target_save')
    combat_server_dice(d20=[15, 1], damage=[4, 3])
    first = await client.post(url + '/reaction', headers=host, json=original)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][attacker.id]['pending_indomitable']
    decision = choice(attacker, combat, prompt, 'indomitable')
    await db_session.refresh(session)
    set_character_control(session, hero if transfer == 'actor' else attacker,
        user_id=attacker.user_id if transfer == 'actor' else hero.user_id)
    await db_session.commit()
    allowed, denied = (guest, host) if transfer == 'actor' else (host, guest)
    assert (await client.post(url + '/reaction', headers=denied, json=decision)).status_code == 403
    combat_server_dice(d20=[20], damage=[1])
    completed = await client.post(url + '/reaction', headers=allowed, json=decision)
    assert completed.status_code == 200, completed.text
    assert not completed.json()['pending_movement']
    original_result = await client.post(url + '/reaction', headers=allowed, json=original)
    assert original_result.status_code == 200, original_result.text
    assert original_result.json()['actor_state']['target_id'] == hero.id
    assert not original_result.json()['pending_save']
    assert (await client.post(url + '/reaction', headers=denied, json=original)).status_code == 403
    assert (await client.post(url + '/move', headers=allowed, json=body)).status_code == 200
    assert (await client.post(url + '/move', headers=denied, json=body)).status_code == 403


async def test_both_riposte_concentration_choices_are_private_in_live_dispatch(client, db_session, cross_ready, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    _, hero, attacker, _, _, host, _ = cross_ready
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, attacker.user_id]))
    url, _, decision = await begin(client, db_session, cross_ready, combat_server_dice, 'both_target_first')
    combat_server_dice(d20=[15, 1, 1], damage=[4, 3])
    sent.reset_mock()
    response = await client.post(url + '/reaction', headers=host, json=decision)
    assert response.status_code == 200, response.text
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    for owner, other in ((hero, attacker), (attacker, hero)):
        snapshot = by_user[owner.user_id]['combat']['turn_states']
        assert 'pending_indomitable' in snapshot[owner.id]
        assert 'pending_indomitable' not in snapshot[other.id]
        prompt = by_user[owner.user_id].get('reaction_prompt')
        assert not prompt or prompt['reactor_character_id'] == owner.id
    assert PENDING_MOVE not in str(by_user)
