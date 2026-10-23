"""Pre-roll maneuver choices belong to the original reaction and movement."""
import asyncio

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_opportunity_precision import prepare as prepare_opportunity, choice
from tests.integration.test_ready_precision import setup_ready, declare, incoming_battle  # noqa: F401
from tests.integration.test_protection_style import protection_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def ready_launch(client, db, battle, *, level=10, ranged=False, declared=False):
    _, _, combat, headers, _ = battle
    actor, body, move = await setup_ready(db, battle, level=level, ranged=ranged, human=True)
    if not declared:
        body.pop('attack_maneuver')
    await declare(client, battle, body)
    await db.refresh(combat)
    combat.current_turn_index = 1
    await db.commit()
    url = f'/game/combat/{battle[0].id}'
    response = await client.post(url + '/move', headers=headers, json=move)
    assert response.status_code == 200, response.text
    return actor, url, move, response.json()['reaction_prompt']


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
async def test_opportunity_pre_roll_precision_preserves_one_cost_and_command(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, level, die):
    session, actor, combat, headers, url, request, decision = await prepare_opportunity(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, level=level)
    response = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert response.status_code == 200, response.text
    prompt = response.json()['reaction_prompt']
    assert [opt['attack_maneuver'] for opt in prompt['options']] == ['none', 'precision']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    command = {**choice(actor, combat, prompt, 'opportunity_attack'), 'attack_maneuver': 'precision'}
    combat_server_dice(d20=[10], damage=[5, 3])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    result = replies[0].json()
    assert result == replies[1].json() and not result['pending_movement']
    roll = result['movement_result']['opportunity_attacks'][0]['attack_result']
    assert roll['precision_attack']['die'] == die and roll['attack_total'] == roll['precision_attack']['original_total'] + 5
    assert (await client.post(url + '/reaction', headers=headers, json={**command, 'attack_maneuver': 'none'})).status_code == 409
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and combat.turn_states[actor.id]['reaction_used']
    assert session.game_state['enemies'][0]['hp_current'] == 94 and combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 200
    assert decision.await_count == 1


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
@pytest.mark.parametrize('ranged', [False, True])
async def test_ready_can_add_precision_at_release(client, db_session, incoming_battle, combat_server_dice, level, die, ranged):
    _, hero, combat, headers, _ = incoming_battle
    actor, url, move, prompt = await ready_launch(client, db_session, incoming_battle, level=level, ranged=ranged)
    assert [opt['attack_maneuver'] for opt in prompt['options']] == ['none', 'precision']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    command = {**choice(actor, combat, prompt, 'ready_attack'), 'attack_maneuver': 'precision'}
    combat_server_dice(d20=[10], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    attack = final['ready_action_results'][0]
    assert attack['attack_result']['precision_attack']['die'] == die and attack['raw_damage'] == 6
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 44
    assert combat.turn_states[actor.id]['reaction_used'] and not combat.turn_states[actor.id].get('attacks_made')
    assert (await client.post(url + '/reaction', headers=headers, json={**command, 'attack_maneuver': 'none'})).status_code == 409


@pytest.mark.parametrize('mode', ['explicit_none', 'legacy', 'legacy_saved_prompt'])
async def test_ready_release_can_override_prior_declaration_without_changing_old_commands(client, db_session,
        incoming_battle, combat_server_dice, mode):
    _, _, combat, headers, _ = incoming_battle
    actor, url, move, prompt = await ready_launch(client, db_session, incoming_battle, declared=True)
    if mode == 'legacy_saved_prompt':
        from services.combat_turn_state_service import get_turn_state, save_turn_state
        await db_session.refresh(combat)
        state = get_turn_state(combat, actor.id)
        state['pending_ready_trigger'] = {key: value for key, value in state['pending_ready_trigger'].items()
            if key != 'default_attack_maneuver'}
        state['pending_ready_trigger']['options'] = [{'type': 'ready_attack', 'label': '发动准备攻击'}]
        save_turn_state(combat, actor.id, state)
        await db_session.commit()
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_ready_trigger']
    assert [opt['attack_maneuver'] for opt in prompt['options']] == ['precision', 'none']
    command = choice(actor, combat, prompt, 'ready_attack')
    if mode == 'explicit_none':
        command['attack_maneuver'] = 'none'
    combat_server_dice(d20=[17], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    roll = final['ready_action_results'][0]['attack_result']
    assert ('precision_attack' in roll) == (mode != 'explicit_none')
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (3 if mode == 'explicit_none' else 2)


@pytest.mark.parametrize('d20', [1, 20])
async def test_pre_roll_precision_is_spent_even_on_natural_one_or_twenty(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, d20):
    _, actor, combat, headers, url, request, _ = await prepare_opportunity(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    command = {**choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack'), 'attack_maneuver': 'precision'}
    combat_server_dice(d20=[d20], damage=[5, 3, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    roll = response.json()['movement_result']['opportunity_attacks'][0]['attack_result']
    assert roll['hit'] == (d20 == 20) and roll['is_crit'] == (d20 == 20) and roll['precision_attack']['roll'] == 5
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('change', ['resource', 'known', 'feint'])
async def test_expired_precision_choice_rejects_then_allows_plain_attack(client, db_session, incoming_battle,
        combat_server_dice, change):
    from services.combat_death_save_service import turn_token
    _, hero, combat, headers, _ = incoming_battle
    actor, url, _, prompt = await ready_launch(client, db_session, incoming_battle)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'resource': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if change == 'known': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if change == 'feint': actor.condition_durations = {'feinting_attack': {'combat_id': combat.id,
        'turn_token': turn_token(combat), 'target_id': hero.id, 'maneuver': {'name': 'feinting', 'die': '1d10', 'spent': True}}}
    await db_session.commit()
    command = {**choice(actor, combat, prompt, 'ready_attack'), 'attack_maneuver': 'precision'}
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert [opt['attack_maneuver'] for opt in snapshot['turn_states'][actor.id]['pending_ready_trigger']['options']] == ['none']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 50 and not combat.turn_states[actor.id].get('reaction_used')
    combat_server_dice(d20=[17, 17], damage=[3, 3])
    response = await client.post(url + '/reaction', headers=headers, json={**command, 'attack_maneuver': 'none'})
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if change == 'resource' else 3)


async def test_accepted_precision_waits_for_protection_and_keeps_the_choice(client, db_session,
        protection_battle, combat_server_dice):
    from services.character_control_service import set_character_control
    from services.dnd_rules import calc_derived
    from tests.integration.test_movement_protection import prepare, choice as protection_choice
    session, guard, combat, headers, _, _ = protection_battle
    move, actor_id, actor = await prepare(db_session, protection_battle, 'character_ready')
    actor.subclass = 'Battle Master'
    actor.class_resources = {'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3}
    actor.derived = calc_derived('Fighter', actor.level, actor.ability_scores, actor.subclass)
    set_character_control(session, actor, user_id=session.user_id)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    command = {**choice(actor, combat, first.json()['reaction_prompt'], 'ready_attack'), 'attack_maneuver': 'precision'}
    waiting = await client.post(url + '/reaction', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['reaction_prompt']['trigger'] == 'ally_attack_declared', waiting.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and not combat.turn_states[actor_id].get('reaction_used')
    combat_server_dice(d20=[10, 12], damage=[6, 3])
    response = await client.post(url + '/reaction', headers=headers,
        json=protection_choice(guard, combat, waiting.json()['reaction_prompt']))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    replay = await client.post(url + '/reaction', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    roll = (await client.post(url + '/move', headers=headers, json=move)).json()['ready_action_results'][0]['attack_result']
    assert roll['disadvantage'] and roll['precision_attack']['roll'] == 6
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_explicit_plain_release_still_allows_precision_after_a_miss(client, db_session,
        incoming_battle, combat_server_dice):
    _, hero, combat, headers, _ = incoming_battle
    actor, url, move, prompt = await ready_launch(client, db_session, incoming_battle, declared=True)
    command = {**choice(actor, combat, prompt, 'ready_attack'), 'attack_maneuver': 'none'}
    combat_server_dice(d20=[10])
    waiting = await client.post(url + '/reaction', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll' and 'precision_attack' not in prompt['attack_result']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'precision_attack'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert not (await client.post(url + '/reaction', headers=headers, json=command)).json()['pending_movement']
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert hero.hp_current == 44 and actor.class_resources['superiority_dice_remaining'] == 2
    assert not (await client.post(url + '/move', headers=headers, json=move)).json()['pending_movement']


async def exercise_commit_fault(client, db, monkeypatch, dice, actor, url, headers, command, after_commit):
    from services import state_revision_service
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('pre-roll choice lost response')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    dice(d20=[10], damage=[5, 3])
    with pytest.raises(RuntimeError, match='pre-roll choice lost response'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    dice(d20=[10], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    await db.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ready_launch_commit_failure_does_not_repeat_costs(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, after_commit):
    _, hero, combat, headers, _ = incoming_battle
    actor, url, _, prompt = await ready_launch(client, db_session, incoming_battle)
    command = {**choice(actor, combat, prompt, 'ready_attack'), 'attack_maneuver': 'precision'}
    await exercise_commit_fault(client, db_session, monkeypatch, combat_server_dice, actor, url, headers, command, after_commit)
    await db_session.refresh(hero)
    assert hero.hp_current == 44


@pytest.mark.parametrize('after_commit', [False, True])
async def test_opportunity_launch_commit_failure_does_not_repeat_costs(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, after_commit):
    session, actor, combat, headers, url, request, _ = await prepare_opportunity(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    command = {**choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack'), 'attack_maneuver': 'precision'}
    await exercise_commit_fault(client, db_session, monkeypatch, combat_server_dice, actor, url, headers, command, after_commit)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 94


@pytest.mark.parametrize('reaction,maneuver', [('decline', 'precision'), ('shield', 'none'), ('opportunity_attack', 'lunging')])
async def test_maneuver_selection_is_restricted_to_supported_launches(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, reaction, maneuver):
    _, actor, combat, headers, url, request, _ = await prepare_opportunity(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    command = {**choice(actor, combat, first.json()['reaction_prompt'], reaction), 'attack_maneuver': maneuver}
    response = await client.post(url + '/reaction', headers=headers, json=command)
    # Lunging is supported, but this actor has only learned Precision.
    assert response.status_code == (409 if maneuver == 'lunging' else 422), response.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and not combat.turn_states[actor.id].get('reaction_used')


@pytest.mark.parametrize('handoff', ['host', 'ai'])
async def test_current_controller_owns_precision_launch_and_its_replay(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, actor, combat, host, url, request, _ = await prepare_opportunity(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    _, hero, _, _, _, _ = shield_battle
    guest = User(id=str(uuid4()), username='launch-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    first = await client.post(url + '/ai-turn', headers=host, json=request)
    assert first.status_code == 200 and first.json()['reaction_prompt'] is None, first.text
    assert 'pending_opportunity_trigger' not in str((await client.get(url, headers=host)).json())
    prompt = (await client.get(url, headers=guest_headers)).json()['turn_states'][actor.id]['pending_opportunity_trigger']
    command = {**choice(actor, combat, prompt, 'opportunity_attack'), 'attack_maneuver': 'precision'}
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=hero.user_id if handoff == 'host' else None)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=command)).status_code == 403
    combat_server_dice(d20=[10], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=host, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=host, json=command)).json() == response.json()
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
