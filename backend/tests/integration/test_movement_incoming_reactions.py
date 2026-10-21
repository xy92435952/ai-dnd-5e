"""Move -> saved incoming hit -> reaction -> original movement, with real HTTP/DB."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived, get_effective_derived
from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, *, evasive=False, sentinel=False):
    session, hero, combat, headers, decision = battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.ability_scores = {**hero.ability_scores, 'dex': 14}
    hero.derived = {**calc_derived('Fighter', 10, hero.ability_scores, hero.subclass), 'hp_max': 30, 'ac': 14}
    hero.known_spells, hero.prepared_spells, hero.concentration = [], [], None
    hero.class_resources = {'maneuvers_known': ['parry', 'evasive'], 'superiority_dice_remaining': 4,
        'indomitable_remaining': 1}
    combat.current_turn_index = 1
    combat.turn_states = {hero.id: {'movement_used': 0, 'movement_max': 6, 'base_movement_max': 6}}
    if sentinel:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'traits': ['Sentinel']}]}
    await db.commit()
    body = {'entity_id': hero.id, 'to_x': 8, 'to_y': 5, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:1:{hero.id}'}
    if evasive: body['evasive_footwork'] = True
    return body


def choice(hero, combat, prompt, kind='parry'):
    return {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}


@pytest.mark.parametrize('kind', ['parry', 'decline', 'evasive', 'prone', 'sentinel', 'downed'])
async def test_move_waits_for_damage_and_replays_final_position(client, db_session, incoming_battle, combat_server_dice, kind):
    session, hero, combat, headers, decision = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=kind == 'evasive', sentinel=kind == 'sentinel')
    if kind == 'prone': hero.conditions = ['prone']
    if kind == 'downed': hero.hp_current = 1
    await db_session.commit()
    before_ac = get_effective_derived(hero)['ac']
    combat_server_dice(d20=[19], damage=[2, 6] if kind == 'evasive' else [6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first['pending_movement'] and first['x'] == 6
    assert any(option['type'] == 'parry' for option in first['reaction_prompt']['options'])
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == (1 if kind == 'downed' else 30)
    pending = combat.turn_states[hero.id]['pending_attack_reaction']
    raw = pending['events'][0]['damage']
    assert pending['events'][0]['target_ac'] == before_ac + (2 if kind == 'evasive' else 0)
    assert PENDING_MOVE not in first['combat']['turn_states'][hero.id]
    assert PENDING_MOVE not in first['turn_state']
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == first
    blocked = await client.post(url + '/move', headers=headers, json={**body, 'request_id': str(uuid4())})
    assert blocked.status_code == 409
    combat_server_dice(d20=[20], damage=[3])
    reaction = choice(hero, combat, first['reaction_prompt'], 'decline' if kind in {'decline', 'downed'} else 'parry')
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=reaction) for _ in range(2)))
    assert all(result.status_code == 200 for result in responses), [result.text for result in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert PENDING_MOVE not in combat.turn_states[hero.id]
    assert not result['pending_movement']
    assert combat.entity_positions[hero.id] == {'x': 6 if kind in {'sentinel', 'downed'} else 8, 'y': 5}
    assert combat.turn_states[hero.id]['movement_used'] == (6 if kind in {'sentinel', 'downed'} else 5 if kind == 'prone' else 2)
    assert hero.hp_current == max(0, (1 if kind == 'downed' else 30) - max(0, raw - (0 if kind in {'decline', 'downed'} else 5)))
    assert hero.class_resources['superiority_dice_remaining'] == 4 - (kind == 'evasive') - (kind not in {'decline', 'downed'})
    assert get_effective_derived(hero)['ac'] == before_ac
    final_move = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert final_move == result['movement_result'] and final_move['x'] == combat.entity_positions[hero.id]['x']
    assert len(final_move['opportunity_attacks']) == 1
    assert decision.await_count == 0


@pytest.mark.parametrize('first_choice', ['decline', 'parry'])
async def test_two_threats_keep_original_rolls_and_same_evasive_window(client, db_session, incoming_battle, combat_server_dice, first_choice):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(id='second', name='Second threat')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 5, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[2, 6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    await db_session.refresh(combat)
    first_raw = combat.turn_states[hero.id]['pending_attack_reaction']['events'][0]['damage']
    combat_server_dice(d20=[18], damage=[3, 5] if first_choice == 'parry' else [5])
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt'], first_choice))
    assert response.status_code == 200, response.text
    result = response.json()
    if first_choice == 'decline':
        assert result['pending_movement'] and result['reaction_prompt']['attacker_id'] == 'second'
        await db_session.refresh(hero)
        assert hero.hp_current == 30 - first_raw
        await db_session.refresh(combat)
        second_raw = combat.turn_states[hero.id]['pending_attack_reaction']['events'][0]['damage']
        combat_server_dice(d20=[1], damage=[3])
        response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, result['reaction_prompt']))
        assert response.status_code == 200, response.text
        result = response.json()
    else:
        second_raw = result['movement_result']['opportunity_attacks'][1]['raw_damage']
    assert not result['pending_movement']
    attacks = result['movement_result']['opportunity_attacks']
    assert len(attacks) == 2 and [attack['attack_result']['d20'] for attack in attacks] == [19, 18]
    assert attacks[0]['attack_result']['target_ac'] == attacks[1]['attack_result']['target_ac']
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - (first_raw if first_choice == 'decline' else max(0, first_raw - 5)) - (max(0, second_raw - 5) if first_choice == 'decline' else second_raw)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert result['actor_state']['hp_current'] == hero.hp_current
    assert result['target_state']['hp_current'] == hero.hp_current


async def test_shield_prevents_sentinel_stop_and_resumes_move(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, sentinel=True)
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt'], 'shield'))
    assert response.status_code == 200, response.text
    assert response.json()['entity_positions'][hero.id] == {'x': 8, 'y': 5}
    assert response.json()['movement_result']['opportunity_attacks'][0]['attack_result']['hit'] is False
    await db_session.refresh(hero)
    assert hero.hp_current == 30 and hero.spell_slots['1st'] == 0


@pytest.mark.parametrize('defense', ['parry', 'none'])
async def test_concentration_indomitable_resumes_without_reapplying_damage(client, db_session, incoming_battle, combat_server_dice, defense):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    hero.concentration = 'Bless'
    if defense == 'none': hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
    await db_session.commit()
    combat_server_dice(d20=[19, 1], damage=[6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    if defense == 'parry':
        combat_server_dice(d20=[1], damage=[1])
        response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt']))
        assert response.status_code == 200, response.text
        first = response.json()
    assert first['pending_movement'] and first['pending_save']
    recovered_move = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert recovered_move['pending_save'] and recovered_move['reaction_prompt']['pending_reaction_id'] == first['reaction_prompt']['pending_reaction_id']
    await db_session.refresh(hero)
    damaged_hp = hero.hp_current
    assert damaged_hp < 30 and hero.concentration == 'Bless'
    combat_server_dice(d20=[20], damage=[1])
    reaction = choice(hero, combat, first['reaction_prompt'], 'indomitable')
    response = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['pending_movement'] and not result['pending_save']
    assert result['entity_positions'][hero.id] == {'x': 8, 'y': 5}
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == result
    await db_session.refresh(hero)
    assert hero.hp_current == damaged_hp and hero.concentration == 'Bless'
    assert hero.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_move_reaction_commit_fault_is_atomic(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage):
    from services import state_revision_service
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    combat_server_dice(d20=[19], damage=[2, 6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    reaction = choice(hero, combat, first['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after_commit': await original(db, session, **kwargs)
        raise RuntimeError('movement reaction commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[20], damage=[3])
    with pytest.raises(RuntimeError, match='movement reaction commit fault'):
        await client.post(url + '/reaction', headers=headers, json=reaction)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if stage == 'before_commit' else 2)
    assert combat.entity_positions[hero.id]['x'] == (6 if stage == 'before_commit' else 8)
    response = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert response.status_code == 200, response.text
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == response.json()
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_last_enemy_retaliation_finishes_movement_before_cleanup(client, db_session, incoming_battle, combat_server_dice):
    from models import CombatState
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    hero.class_resources = {**hero.class_resources, 'temporary_hp': 1,
        'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    combat_server_dice(d20=[20], damage=[10])
    reaction = choice(hero, combat, first['reaction_prompt'])
    response = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['combat_over'] and not result['pending_movement']
    assert result['entity_positions'][hero.id]['x'] == 8
    assert result['movement_result']['combat'] is None
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == result
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == result['movement_result']
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 30 and hero.class_resources['temporary_hp'] == 1
    assert not session.combat_active
    # The old ORM object remains in this fixture session's identity map; query the table.
    from sqlalchemy import select
    assert await db_session.scalar(select(CombatState).where(CombatState.id == combat.id)) is None


@pytest.mark.parametrize('kind', ['hellish_rebuke', 'decline'])
async def test_after_damage_reaction_keeps_move_waiting_without_second_damage(client, db_session, incoming_battle, combat_server_dice, kind):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    hero.known_spells, hero.spell_slots = ['Hellish Rebuke'], {'1st': 1}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert response.status_code == 200, response.text
    after = response.json()
    assert after['pending_movement'] and any(option['type'] == 'hellish_rebuke' for option in after['reaction_prompt']['options'])
    await db_session.refresh(hero)
    damaged_hp = hero.hp_current
    assert damaged_hp < 30
    combat_server_dice(d20=[1], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, after['reaction_prompt'], kind))
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    assert response.json()['entity_positions'][hero.id]['x'] == 8
    await db_session.refresh(hero)
    assert hero.hp_current == damaged_hp
    assert hero.spell_slots['1st'] == (0 if kind == 'hellish_rebuke' else 1)


async def test_new_controller_can_finish_old_move_and_old_controller_cannot_replay(client, db_session, incoming_battle, combat_server_dice, sample_user):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='movement-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    reaction = choice(hero, combat, first['reaction_prompt'])
    assert (await client.post(url + '/reaction', headers=guest_headers, json=reaction)).status_code == 403
    assert (await client.post(url + '/move', headers=guest_headers, json=body)).status_code == 403
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest_headers, json={**reaction, 'target_id': 'unrelated'})).status_code == 409
    combat_server_dice(d20=[20], damage=[3])
    response = await client.post(url + '/reaction', headers=guest_headers, json=reaction)
    assert response.status_code == 200, response.text
    assert response.json()['entity_positions'][hero.id]['x'] == 8
    assert (await client.post(url + '/move', headers=guest_headers, json=body)).json() == response.json()['movement_result']
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).status_code == 403
    assert (await client.post(url + '/move', headers=headers, json=body)).status_code == 403


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_first_move_commit_fault_keeps_hit_and_paid_evasive_together(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage):
    from api.combat import movement
    from services.state_revision_service import COMBAT_BATCH_KEY
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle, evasive=True)
    original = movement.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(COMBAT_BATCH_KEY): return await original(db, session, **kwargs)
        if stage == 'after_commit': await original(db, session, **kwargs)
        raise RuntimeError('initial movement commit fault')
    monkeypatch.setattr(movement, 'commit_revisioned', fail)
    combat_server_dice(d20=[19], damage=[2, 6])
    url = f'/game/combat/{session.id}/move'
    with pytest.raises(RuntimeError, match='initial movement commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(movement, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (4 if stage == 'before_commit' else 3)
    assert bool(combat.turn_states[hero.id].get(PENDING_MOVE)) == (stage == 'after_commit')
    combat_server_dice(d20=[19], damage=[2, 6])
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200 and response.json()['pending_movement'], response.text
    assert (await client.post(url, headers=headers, json=body)).json() == response.json()
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 3 and hero.hp_current == 30


@pytest.mark.parametrize('kind', ['spent_reaction', 'empty_dice', 'resistance', 'immune', 'miss'])
async def test_unavailable_parry_does_not_block_or_spend_but_damage_still_uses_defenses(client, db_session, incoming_battle, combat_server_dice, kind):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare(db_session, incoming_battle)
    if kind == 'spent_reaction':
        combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'reaction_used': True}}
    else:
        hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if kind == 'resistance': hero.derived = {**hero.derived, 'resistances': ['slashing']}
    if kind == 'immune': hero.derived = {**hero.derived, 'immunities': ['slashing']}
    await db_session.commit()
    combat_server_dice(d20=[1 if kind == 'miss' else 19], damage=[6])
    response = await client.post(f'/game/combat/{session.id}/move', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['pending_movement'] and result['x'] == 8
    await db_session.refresh(hero)
    attack = result['opportunity_attacks'][0]
    raw = attack.get('raw_damage', 0)
    expected = raw // 2 if kind == 'resistance' else 0 if kind in {'immune', 'miss'} else raw
    assert hero.hp_current == 30 - expected
    assert hero.class_resources['superiority_dice_remaining'] == (4 if kind == 'spent_reaction' else 0)
