"""Environmental damage and its concentration save survive each durable parent."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from tests.integration.test_indomitable_hazards import hazard_battle, choice, add_passenger  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_arcane_charge_indomitable import charge_battle  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_reaction_move_indomitable_hazards import prepare_root
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401
from tests.integration.test_movement_incoming_reactions import incoming_battle  # noqa: F401
from tests.integration.test_jump_landing_indomitable import landing_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture(params=['ordinary', 'turn_start', 'arcane_charge', 'maneuver', 'ready', 'pushing'])
def family_context(request):
    name = {'ordinary': 'hazard_battle', 'turn_start': 'turn_hazard_battle', 'arcane_charge': 'charge_battle',
        'maneuver': 'maneuver_battle', 'ready': 'maneuver_battle', 'pushing': 'pushing_battle'}[request.param]
    return request.param, request.getfixturevalue(name)


async def prepare_family(client, db, context, dice, *, environment_save=False):
    kind, fixture = context
    if kind == 'ordinary':
        session, actor, combat, headers, command = fixture
        url, endpoint = f'/game/combat/{session.id}', '/move'
    elif kind == 'turn_start':
        session, _, actor, combat, headers, url = fixture
        command, endpoint = turn_request(combat), '/end-turn'
    elif kind == 'arcane_charge':
        session, actor, combat, headers, url, command = fixture
        endpoint = '/class-feature'
    elif kind in {'maneuver', 'ready'}:
        session, combat, _, actor, headers, _, _ = fixture
        url, endpoint, command, _ = await prepare_root(client, db, fixture, kind)
    else:
        session, combat, _, actor, headers, url, _ = fixture
        command = await prepare_hit(client, fixture, dice)
        endpoint = '/damage-roll'
    for item in (session, combat, actor):
        await db.refresh(item)
    actor.concentration = 'Bless'
    if not environment_save:
        grid = deepcopy(combat.grid_data)
        for cell in grid.values():
            if isinstance(cell, dict):
                cell.pop('save_dc', None)
                cell.pop('save_ability', None)
        combat.grid_data = grid
    await db.commit()
    return session, actor, combat, headers, url, endpoint, command


def hazard_from_root(kind, root):
    if kind == 'ordinary':
        assert len(root['hazard_results']) == 1
        return root['hazard_results'][0]
    if kind == 'turn_start':
        return root['turn_start_hazard']
    if kind == 'arcane_charge':
        return root['special_action']['hazard_result']
    if kind == 'maneuver':
        assert len(root['reaction_effect']['hazards']) == 1
        return root['reaction_effect']['hazards'][0]
    if kind == 'ready':
        assert len(root['ready_action_results'][0]['hazards']) == 1
        return root['ready_action_results'][0]['hazards'][0]
    assert len(root['maneuver_effect']['hazards']) == 1
    return root['maneuver_effect']['hazards'][0]


@pytest.mark.parametrize('environment_save', [False, True])
@pytest.mark.parametrize('decision', ['indomitable', 'decline'])
async def test_hazard_concentration_resumes_original_action_once(client, db_session, family_context,
        combat_server_dice, environment_save, decision):
    kind, _ = family_context
    _, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session, family_context,
        combat_server_dice, environment_save=environment_save)
    hp_before = actor.hp_current
    combat_server_dice(d20=[18, 1] if kind == 'pushing' else [1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    original = current = first.json()
    weapon_damage = original['total_damage'] if kind == 'pushing' else 0
    previous_choice = None
    if environment_save:
        await db_session.refresh(actor)
        assert actor.hp_current == hp_before - weapon_damage
        previous_choice = choice(actor, combat, current['reaction_prompt'], 'decline')
        combat_server_dice(d20=[1], damage=[1])
        stage = await client.post(url + '/reaction', headers=headers, json=previous_choice)
        assert stage.status_code == 200 and stage.json()['pending_save'], stage.text
        current = stage.json()
        assert (await client.post(url + '/reaction', headers=headers, json=previous_choice)).json() == current
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    position = deepcopy(combat.entity_positions[actor.id])
    paid = actor.hp_current
    assert paid == hp_before - weapon_damage - 5
    assert actor.concentration == 'Bless' and actor.class_resources['indomitable_remaining'] == 2
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][actor.id]['pending_indomitable']
    assert prompt['save_result']['ability'] == 'con'
    assert '伤害后的专注豁免' in prompt['context']
    assert 'completed_hazard' not in str(snapshot) and 'hazard_receipts' not in str(snapshot)
    assert (await client.post(url + endpoint, headers=headers, json=command)).json()['pending_save']
    combat_server_dice(d20=[18], damage=[1])
    answer = choice(actor, combat, prompt, decision)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and not a.json()['pending_save']
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == paid
    assert actor.concentration == ('Bless' if decision == 'indomitable' else None)
    assert actor.class_resources['indomitable_remaining'] == (1 if decision == 'indomitable' else 2)
    assert not combat.turn_states[actor.id].get('pending_indomitable')
    root = (await client.post(url + endpoint, headers=headers, json=command)).json()
    assert not root['pending_save']
    hazard = hazard_from_root(kind, root)
    assert hazard['rolled_damage'] == hazard['damage'] == 5
    assert hazard['concentration_check']['broke'] == (decision == 'decline')
    assert bool(hazard['saving_throw']) == environment_save
    if decision == 'indomitable':
        assert a.json()['dice_roll']['label'] == '不屈：专注豁免'
    if kind in {'turn_start', 'arcane_charge'}:
        assert combat.entity_positions[actor.id] == position
    if kind == 'ordinary':
        assert combat.turn_states[actor.id]['movement_used'] == 2
    if kind in {'maneuver', 'ready'}:
        assert combat.turn_states[actor.id]['reaction_used']
        assert combat.turn_states[actor.id]['movement_used'] == 25
    if previous_choice:
        old = (await client.post(url + '/reaction', headers=headers, json=previous_choice)).json()
        assert not old['pending_save'] and old['reaction_prompt'] is None
        assert old['reaction_effect']['hazard']['concentration_check'] == hazard['concentration_check']
        assert old['dice_result']['hazard']['concentration_check'] == hazard['concentration_check']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_concentration_commit_recovery_preserves_damage_and_parent(client, db_session, family_context,
        combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service, arcane_charge_hazard_service, combat_pushing_hazard_service
    from services import combat_reaction_move_continuation_service
    kind, _ = family_context
    _, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session,
        family_context, combat_server_dice)
    combat_server_dice(d20=[18, 1] if kind == 'pushing' else [1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db_session.refresh(actor)
    hp_after = actor.hp_current
    request = choice(actor, combat, first.json()['reaction_prompt'])
    module = (arcane_charge_hazard_service if kind == 'arcane_charge' else
        combat_pushing_hazard_service if kind == 'pushing' else
        combat_reaction_move_continuation_service if kind in {'maneuver', 'ready'} else state_revision_service)
    commit = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('hazard concentration commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    combat_server_dice(d20=[18], damage=[1])
    with pytest.raises(RuntimeError, match='hazard concentration commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    recovered = await client.post(url + '/reaction', headers=headers, json=request)
    assert recovered.status_code == 200 and not recovered.json()['pending_save'], recovered.text
    await db_session.refresh(actor)
    assert actor.hp_current == hp_after and actor.class_resources['indomitable_remaining'] == 1
    root = (await client.post(url + endpoint, headers=headers, json=command)).json()
    assert not root['pending_save'] and not hazard_from_root(kind, root)['concentration_check']['broke']


@pytest.mark.parametrize('change', ['resource', 'position', 'spell', 'turn', 'target'])
async def test_stale_concentration_choice_does_not_repeat_injury(client, db_session, hazard_battle,
        combat_server_dice, change):
    _, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session,
        ('ordinary', hazard_battle), combat_server_dice)
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    request = choice(actor, combat, first.json()['reaction_prompt'])
    if change == 'resource': actor.class_resources = {'indomitable_remaining': 0}
    if change == 'spell': actor.concentration = 'Shield of Faith'
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 4, 'y': 2}}
    if change == 'turn': combat.round_number += 1
    if change == 'target': request['target_id'] = 'enemy'
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[1])
    failed = await client.post(url + '/reaction', headers=headers, json=request)
    assert failed.status_code in {400, 409}, failed.text
    await db_session.refresh(actor)
    assert actor.hp_current == 55 and actor.class_resources['indomitable_remaining'] == (0 if change == 'resource' else 2)
    if change in {'resource', 'target'}:
        declined = await client.post(url + '/reaction', headers=headers,
            json=choice(actor, combat, first.json()['reaction_prompt'], 'decline'))
        assert declined.status_code == 200 and not declined.json()['pending_movement'], declined.text
        await db_session.refresh(actor)
        assert actor.hp_current == 55 and actor.concentration is None


@pytest.mark.parametrize('mode', ['temporary_hp', 'zero_damage', 'down', 'no_resource', 'ai'])
async def test_environment_damage_concentration_boundaries(client, db_session, hazard_battle,
        combat_server_dice, mode):
    from services.character_control_service import set_character_control
    from services.combat_temporary_hp_service import apply_generic_temporary_hp_to_character
    session, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session,
        ('ordinary', hazard_battle), combat_server_dice)
    if mode == 'temporary_hp': apply_generic_temporary_hp_to_character(actor, amount=10, source='test')
    if mode == 'zero_damage': actor.derived = {**actor.derived, 'immunities': ['fire']}
    if mode == 'down': actor.hp_current = 2
    if mode == 'no_resource': actor.class_resources = {'indomitable_remaining': 0}
    if mode == 'ai': set_character_control(session, actor, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[1, 18], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    if mode == 'temporary_hp':
        assert first.json()['pending_save']
        done = await client.post(url + '/reaction', headers=headers,
            json=choice(actor, combat, first.json()['reaction_prompt']))
        assert done.status_code == 200 and not done.json()['pending_save'], done.text
    else:
        assert not first.json()['pending_save']
    await db_session.refresh(actor)
    root = (await client.post(url + endpoint, headers=headers, json=command)).json()
    result = hazard_from_root('ordinary', root)
    if mode == 'zero_damage':
        assert actor.hp_current == 60 and actor.concentration == 'Bless' and not result.get('concentration_check')
    elif mode == 'down':
        assert actor.hp_current == 0 and actor.concentration is None
        assert result['concentration_check']['automatic'] and result['concentration_check']['broke']
    elif mode == 'temporary_hp':
        assert actor.hp_current == 60 and result['temporary_hp_after'] == 5
        assert actor.class_resources['indomitable_remaining'] == 1
    elif mode == 'ai':
        assert actor.hp_current == 55 and actor.concentration == 'Bless'
        assert actor.class_resources['indomitable_remaining'] == 1
    else:
        assert actor.hp_current == 55 and actor.concentration is None


@pytest.mark.parametrize('held', [False, True])
@pytest.mark.parametrize('decision', ['indomitable', 'decline'])
async def test_hazard_concentration_cleans_linked_effects_and_held_spell(client, db_session, hazard_battle,
        combat_server_dice, held, decision):
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session,
        ('ordinary', hazard_battle), combat_server_dice)
    if held:
        actor.concentration = '准备法术: 魔法飞弹'
        actor.spell_slots = {'1st': 0}
        combat.turn_states = {**combat.turn_states, actor.id: {**DEFAULT_TURN_STATE, 'ready_action': build_ready_spell_payload(
            actor_id=actor.id, actor_name=actor.name, target_id='enemy', target_name='Watcher',
            spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True, slot_key='1st',
            slots_remaining=0, concentration_spell_name=actor.concentration)}}
    else:
        actor.concentration = 'Web'
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(conditions=['restrained'], condition_durations={'restrained': 10})
        track_concentration_condition(enemies[0], 'restrained', caster_id=actor.id,
            spell_name='Web', condition_preexisting=False)
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, first.json()['reaction_prompt'], decision))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    hazard = done.json()['movement_result']['hazard_result']
    if held:
        assert actor.spell_slots == {'1st': 0}
        assert bool(combat.turn_states[actor.id].get('ready_action')) == (decision == 'indomitable')
        if decision == 'decline':
            assert hazard['target_state']['ready_action_failed']['reason'] == 'concentration_lost'
    else:
        assert ('restrained' in session.game_state['enemies'][0]['conditions']) == (decision == 'indomitable')
        if decision == 'decline': assert hazard['concentration_effect_updates']


async def test_consecutive_hazards_keep_distinct_checks_and_current_receipts(client, db_session, hazard_battle,
        combat_server_dice):
    _, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session,
        ('ordinary', hazard_battle), combat_server_dice)
    combat.grid_data = {**combat.grid_data, '3_1': {**combat.grid_data['2_1'], 'label': 'Second flame'}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    previous = choice(actor, combat, first.json()['reaction_prompt'])
    combat_server_dice(d20=[18, 1], damage=[4])
    middle = await client.post(url + '/reaction', headers=headers, json=previous)
    assert middle.status_code == 200 and middle.json()['pending_save'], middle.text
    await db_session.refresh(actor)
    assert actor.hp_current == 51 and actor.concentration == 'Bless'
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, middle.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    hazards = done.json()['movement_result']['hazard_results']
    assert [h['final_damage'] for h in hazards] == [5, 4]
    assert [h['concentration_check']['broke'] for h in hazards] == [False, True]
    replay = (await client.post(url + '/reaction', headers=headers, json=previous)).json()
    assert not replay['pending_save'] and replay['movement_result'] == done.json()['movement_result']


@pytest.mark.parametrize('decision', ['indomitable', 'decline'])
async def test_interrupted_jump_waits_after_landing_damage(client, db_session, landing_battle,
        combat_server_dice, decision):
    _, actor, combat, headers, url, command = landing_battle
    actor.concentration = 'Bless'
    combat.grid_data = {'6_5': {'type': 'hazard', 'label': 'Landing fire', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[4])
    first = await client.post(url + '/move', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    weapon_choice = choice(actor, combat, first.json()['reaction_prompt'], 'decline')
    combat_server_dice(d20=[18, 1], damage=[5])
    landed = await client.post(url + '/reaction', headers=headers, json=weapon_choice)
    assert landed.status_code == 200 and landed.json()['pending_save'], landed.text
    assert landed.json()['reaction_prompt']['save_result']['ability'] == 'con'
    await db_session.refresh(actor)
    hp_after = actor.hp_current
    jump = deepcopy(landed.json()['movement_result']['movement']['jump'])
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, landed.json()['reaction_prompt'], decision))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = done.json()['movement_result']
    assert final['movement']['jump'] == jump and final['movement_used'] == 5
    assert len(final['hazard_results']) == 1 and final['hazard_result']['damage'] == 5
    assert final['hazard_result']['concentration_check']['broke'] == (decision == 'decline')
    await db_session.refresh(actor)
    assert actor.hp_current == hp_after
    old = (await client.post(url + '/reaction', headers=headers, json=weapon_choice)).json()
    assert old['movement_result'] == final and not old['pending_save']


@pytest.mark.parametrize('handoff', [False, True])
async def test_passenger_concentration_is_private_and_follows_controller(client, db_session, hazard_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, host, command = hazard_battle
    actor = await add_passenger(db_session, hazard_battle)
    actor.concentration = 'Bless'
    combat.grid_data = {key: {k: value for k, value in cell.items() if k not in {'save_dc', 'save_ability'}}
        for key, cell in combat.grid_data.items()}
    guest = User(id=str(uuid4()), username='hazard-concentration-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[5])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=host, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['reaction_prompt'] is None
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('completed_hazard' not in str(data) and 'hazard_receipts' not in str(data)
        for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == hero.user_id)
    prompt = (await client.get(url, headers=auth)).json()['turn_states'][actor.id]['pending_indomitable']
    request = choice(actor, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=request)).status_code == 403
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, actor, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=auth, json=request)).status_code == 403
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=host if handoff else auth, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == actor.hp_current == 55
    root = (await client.post(url + '/move', headers=host, json=command)).json()
    assert len(root['hazard_results']) == 2 and not root['pending_movement']


@pytest.mark.parametrize('die', ['used', 'other'])
async def test_environment_concentration_replaces_only_selected_advantage_die(client, db_session,
        hazard_battle, combat_server_dice, die):
    from services.dnd_rules import calc_derived
    _, actor, combat, headers, url, endpoint, command = await prepare_family(client, db_session,
        ('ordinary', hazard_battle), combat_server_dice)
    actor.subclass, actor.feats, actor.known_spells = 'Eldritch Knight', [{'name': 'War Caster'}], ['Shield']
    actor.derived = calc_derived('Fighter', 13, actor.ability_scores, actor.subclass, feats=actor.feats)
    await db_session.commit()
    combat_server_dice(d20=[1, 2], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['save_result']['advantage'] and prompt['save_result']['d20'] == 2
    assert prompt['save_result']['other_roll'] == 1
    combat_server_dice(d20=[18], damage=[1])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, prompt, indomitable_die=die))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    check = done.json()['movement_result']['hazard_result']['concentration_check']
    assert check['d20'] == 18 and check['other_roll'] == (1 if die == 'used' else 2)
    assert check['indomitable']['rolls'] == [18]
    await db_session.refresh(actor)
    assert actor.hp_current == 55 and actor.class_resources['indomitable_remaining'] == 1
