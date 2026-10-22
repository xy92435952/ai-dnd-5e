"""A moving enemy waits for a hit maneuver before receiving the saved damage."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_movement_precision_service import FRAME, PROMPT
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_opportunity_precision import prepare, choice

pytestmark = pytest.mark.integration


async def setup(client, db, battle, turn_intent, dice, monkeypatch, name, *, level=10, critical=False, enemy_change=None, action='dash', last_enemy=False):
    session, actor, combat, headers, url, request, decision = await prepare(client, db, battle, turn_intent, monkeypatch, level=level, action=action)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': [name]}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(enemy_change or {})
    if name == 'disarm':
        enemies[0]['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'gear': [{'name': 'Torch', 'held': True}]}
    session.game_state = {**session.game_state, 'enemies': enemies[:1] if last_enemy else enemies}
    await db.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    dice(d20=[20 if critical else 17], damage=[3, 3])
    trigger = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    waiting = await client.post(url + '/reaction', headers=headers, json=trigger)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['maneuver_stage'] == 'hit' and prompt['attack_result']['hit'] and FRAME not in str(waiting.json())
    return session, actor, combat, headers, url, request, decision, trigger, prompt


def select(actor, combat, prompt, kind=None):
    option = prompt['options'][0]
    command = choice(actor, combat, prompt, kind or option['type'])
    if not kind and option.get('maneuver_item_key'):
        command['maneuver_item_key'] = option['maneuver_item_key']
    return command


@pytest.mark.parametrize('name', ['trip', 'distracting'])
async def test_second_attacker_is_offered_only_if_original_step_can_continue(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, name):
    from uuid import uuid4
    from models import Character
    from tests.integration.test_opportunity_precision import make_master
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session,
        shield_battle, combat_turn_intent, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': [name]}
    second = Character(id=str(uuid4()), user_id=actor.user_id, session_id=session.id, name='Second guard',
        char_class='Fighter', race='Human', level=10, is_player=False, hp_current=30,
        ability_scores=deepcopy(actor.ability_scores), conditions=[], class_resources={})
    make_master(session, second)
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], second.id]}
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 8, 'y': 4}}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == actor.id
    trigger = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    combat_server_dice(d20=[17], damage=[3, 3])
    waiting = await client.post(url + '/reaction', headers=headers, json=trigger)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['maneuver_stage'] == 'hit'
    combat_server_dice(d20=[1], damage=[5])
    command = select(actor, combat, prompt)
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['pending_movement'] is (name == 'distracting')
    if name == 'distracting':
        offer = result['reaction_prompt']
        assert offer['reactor_character_id'] == second.id and offer['trigger'] == 'opportunity_attack_offer'
        # Replaying the first attack follows the current second actor's choice.
        replay = await client.post(url + '/reaction', headers=headers, json=command)
        assert replay.json()['reaction_prompt']['pending_reaction_id'] == offer['pending_reaction_id']
        response = await client.post(url + '/reaction', headers=headers, json=choice(second, combat, offer, 'decline'))
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    else:
        assert result['movement_result']['movement_stop']['reason'] == 'prone'
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(second)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 89
    assert actor.class_resources['superiority_dice_remaining'] == 2 and second.class_resources['superiority_dice_remaining'] == 3
    assert not combat.turn_states.get(second.id, {}).get('reaction_used')
    assert combat.entity_positions['target'] == {'x': 7 if name == 'trip' else 6, 'y': 5}
    for previous in (command, trigger):
        replay = await client.post(url + '/reaction', headers=headers, json=previous)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('name,condition', [('trip', 'prone'), ('goading', 'goaded'), ('menacing', 'frightened'),
    ('distracting', 'distracted'), ('disarm', None)])
async def test_hit_choice_keeps_weapon_dice_and_applies_one_effect(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, name, condition):
    session, actor, combat, headers, url, request, decision, trigger, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, name)
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 and actor.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[actor.id]['reaction_used'] and combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert 'damage_roll' not in prompt
    snapshot = (await client.get(url, headers=headers)).json()
    assert FRAME not in str(snapshot) and snapshot['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1], damage=[5])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    result = replies[0].json()
    assert result == replies[1].json() and not result['pending_movement']
    attack = result['movement_result']['opportunity_attacks'][0]
    assert attack['attack_result'] == prompt['attack_result'] and attack['damage'] == 11
    assert attack['maneuver_damage']['total'] == 5 and attack['maneuver_damage']['faces'] == 10
    assert result['dice_roll']['result'] == 5
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 89 and actor.class_resources['superiority_dice_remaining'] == 2
    if condition:
        assert condition in target['conditions']
    if name == 'disarm':
        assert attack['maneuver_effect']['dropped']
        assert len(session.game_state['ground_items']) == 1
    assert combat.entity_positions['target'] == {'x': 7 if name == 'trip' else 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == (1 if name == 'trip' else 2)
    if name == 'trip':
        assert result['movement_result']['movement_stop']['reason'] == 'prone'
    assert FRAME not in combat.turn_states[actor.id]
    assert not (await client.post(url + '/reaction', headers=headers, json=trigger)).json()['pending_movement']
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and decision.await_count == 1, done.text


@pytest.mark.parametrize('mode', ['decline', 'save_success', 'huge', 'immune', 'legendary', 'resistance', 'critical', 'level3', 'level18'])
async def test_trip_damage_and_save_boundaries(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, monkeypatch, mode):
    changes = {'huge': {'size': 'Huge'}, 'immune': {'condition_immunities': ['prone']},
        'legendary': {'legendary_resistances': 1}, 'resistance': {'resistances': ['slashing']}}.get(mode)
    session, actor, combat, headers, url, _, _, trigger, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'trip',
        level=3 if mode == 'level3' else 18 if mode == 'level18' else 10, critical=mode == 'critical', enemy_change=changes)
    combat_server_dice(d20=[20 if mode == 'save_success' else 1], damage=[5, 5])
    response = await client.post(url + '/reaction', headers=headers,
        json=select(actor, combat, prompt, 'decline' if mode == 'decline' else None))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    attack = response.json()['movement_result']['opportunity_attacks'][0]
    expected = 6 if mode == 'decline' else 5 if mode == 'resistance' else 19 if mode == 'critical' else 11
    assert attack['damage'] == expected
    await db_session.refresh(session)
    await db_session.refresh(actor)
    target = session.game_state['enemies'][0]
    assert target['hp_current'] == 100 - expected
    assert ('prone' in target['conditions']) == (mode not in {'decline', 'save_success', 'huge', 'immune', 'legendary'})
    assert actor.class_resources['superiority_dice_remaining'] == (3 if mode == 'decline' else 2)
    if mode != 'decline':
        assert attack['maneuver_damage']['faces'] == (8 if mode == 'level3' else 12 if mode == 'level18' else 10)
        assert attack['maneuver_damage']['count'] == (2 if mode == 'critical' else 1)
    assert not (await client.post(url + '/reaction', headers=headers, json=trigger)).json()['pending_movement']


@pytest.mark.parametrize('change', ['resource', 'known', 'position', 'turn', 'target', 'identity'])
async def test_invalid_choice_does_not_apply_damage_and_resource_loss_can_decline(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, change):
    session, actor, combat, headers, url, _, _, _, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'distracting')
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    command = select(actor, combat, prompt)
    if change == 'resource': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if change == 'known': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 1, 'y': 1}}
    if change == 'turn': combat.round_number += 1
    if change == 'target': command['target_id'] = actor.id
    if change == 'identity': command['pending_reaction_id'] += '-other'
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    if change in {'resource', 'known'}:
        snapshot = (await client.get(url, headers=headers)).json()
        assert snapshot['turn_states'][actor.id][PROMPT]['options'] == []
        combat_server_dice(d20=[1], damage=[1])
        response = await client.post(url + '/reaction', headers=headers, json=select(actor, combat, prompt, 'decline'))
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 94


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('name', ['trip', 'disarm'])
async def test_hit_choice_commit_fault_keeps_damage_item_and_dice_atomic(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, after_commit, name):
    from services import state_revision_service
    session, actor, combat, headers, url, _, _, _, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, name)
    command = select(actor, combat, prompt)
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('hit maneuver lost response')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[1], damage=[5])
    with pytest.raises(RuntimeError, match='hit maneuver lost response'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    assert session.game_state['enemies'][0]['hp_current'] == (89 if after_commit else 100)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and session.game_state['enemies'][0]['hp_current'] == 89
    if name == 'disarm':
        assert len(session.game_state['ground_items']) == 1


@pytest.mark.parametrize('handoff', ['guest', 'host', 'ai'])
async def test_hit_choice_follows_current_operator_and_hides_private_weapon_dice(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, actor, combat, host, url, _, _, _, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'distracting')
    _, hero, _, _, _, _ = shield_battle
    guest = User(id=str(uuid4()), username='hit-maneuver-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    await db_session.refresh(actor)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    command = select(actor, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    snapshot = (await client.get(url, headers=host)).json()
    assert PROMPT not in str(snapshot) and FRAME not in str(snapshot)
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert snapshot['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    assert FRAME not in str(snapshot)
    if handoff != 'guest':
        await db_session.refresh(session)
        set_character_control(session, actor, user_id=hero.user_id if handoff == 'host' else None)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_headers, json=command)).status_code == 403
    controller = guest_headers if handoff == 'guest' else host
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=controller, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'] and FRAME not in str(response.json()), response.text
    assert (await client.post(url + '/reaction', headers=controller, json=command)).json() == response.json()
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_pre_roll_precision_excludes_a_second_hit_maneuver(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['precision', 'trip']}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    command = {**choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack'), 'attack_maneuver': 'precision'}
    combat_server_dice(d20=[10], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'] and not response.json()['reaction_prompt'], response.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and session.game_state['enemies'][0]['hp_current'] == 94


async def test_weapon_changes_after_hit_do_not_reroll_saved_damage(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, _, _, _, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'distracting')
    await db_session.refresh(actor)
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    actor.derived = {**actor.derived, 'ability_modifiers': {**actor.derived['ability_modifiers'], 'str': 10}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=select(actor, combat, prompt))
    assert response.status_code == 200 and response.json()['movement_result']['opportunity_attacks'][0]['damage'] == 11, response.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 89


@pytest.mark.parametrize('name', ['trip', 'distracting'])
async def test_original_ai_attack_finishes_after_hit_choice_without_new_decision(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, name):
    _, actor, combat, headers, url, request, decision, _, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, name, action='attack')
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=select(actor, combat, prompt))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    combat_server_dice(d20=[2], damage=[1])
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 0, done.text
    assert decision.await_count == 1
    await db_session.refresh(combat)
    assert 'ai_attack_continuation' not in combat.turn_states['target']


async def test_last_enemy_dies_once_and_original_choices_replay_after_combat_cleanup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, _, _, trigger, prompt = await setup(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, 'distracting',
        enemy_change={'hp_current': 5}, last_enemy=True)
    command = select(actor, combat, prompt)
    combat_server_dice(d20=[1], damage=[5])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['combat_over'], response.text
    for original in (command, trigger):
        replay = await client.post(url + '/reaction', headers=headers, json=original)
        assert replay.status_code == 200 and replay.json()['combat_over'] and FRAME not in str(replay.json()), replay.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert not session.combat_active and actor.class_resources['superiority_dice_remaining'] == 2
