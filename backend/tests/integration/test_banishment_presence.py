"""Saved absence must win over stale board coordinates and ordinary HP."""
from copy import deepcopy

import pytest

from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration
STATUSES = ['active', 'return_pending', 'departed']


async def absent(db, session, combat, actor, *, who='target', status='active', keep_position=True):
    marker = {'combat_id': str(combat.id), 'cast_id': 'saved-banishment', 'status': status}
    await db.refresh(session)
    await db.refresh(actor)
    identity = str(actor.id) if who == 'actor' else 'target'
    if who == 'actor':
        actor.class_resources = {**(actor.class_resources or {}), 'banishment': marker}
    else:
        state = deepcopy(session.game_state)
        state['enemies'][0]['class_resources'] = {'banishment': marker}
        session.game_state = state
    if not keep_position:
        await db.refresh(combat)
        combat.entity_positions = {k: v for k, v in combat.entity_positions.items() if k != identity}
    await db.commit()


@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('keep_position', [False, True])
async def test_attack_rejects_absence_before_dice_or_budget(client, db_session, battle, sample_character,
        status, who, keep_position):
    session, combat, headers, body, calls = battle
    await absent(db_session, session, combat, sample_character, who=who, status=status, keep_position=keep_position)
    result = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=body)
    assert result.status_code in {400, 404, 409}, result.text
    assert not calls
    await db_session.refresh(combat)
    assert not combat.turn_states.get(sample_character.id, {}).get('attacks_made')


@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('keep_position', [False, True])
async def test_legacy_move_does_not_recreate_absent_actor(client, db_session, battle, sample_character,
        combat_turn_intent, status, keep_position):
    session, combat, headers, _, calls = battle
    await absent(db_session, session, combat, sample_character, who='actor', status=status, keep_position=keep_position)
    before = deepcopy(combat.entity_positions)
    command = await combat_turn_intent(session.id, {'entity_id': sample_character.id, 'to_x': 5, 'to_y': 6})
    result = await client.post(f'/game/combat/{session.id}/move', headers=headers, json=command)
    assert result.status_code in {400, 409}, result.text
    assert 'banished' in result.text or '放逐' in result.text
    await db_session.refresh(combat)
    assert combat.entity_positions == before and not calls


@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_saved_hit_cancels_and_recovers_without_new_dice(client, db_session, battle, sample_character,
        monkeypatch, who, after_commit):
    from api.combat import attack_rolls
    session, combat, headers, body, calls = battle
    url = f'/game/combat/{session.id}'
    hit = await client.post(url+'/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200 and hit.json()['hit'], hit.text
    command = {'pending_attack_id': hit.json()['pending_attack_id']}
    await absent(db_session, session, combat, sample_character, who=who)
    before = list(calls)
    commit = attack_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('lost cancellation')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='lost cancellation'):
        await client.post(url+'/damage-roll', headers=headers, json=command)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
    result = await client.post(url+'/damage-roll', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['resolution'] == 'interrupted', result.text
    assert not result.json()['dice_result']['damage_rolled'] and calls == before
    assert (await client.post(url+'/damage-roll', headers=headers, json=command)).json() == result.json()
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.turn_states[sample_character.id]['attacks_made'] == 1
    assert 'pending_attack' not in combat.turn_states[sample_character.id]
    assert session.game_state['enemies'][0]['hp_current'] == 100


@pytest.mark.parametrize('who', ['actor', 'target'])
async def test_weapon_die_choice_cancels_absent_hit(client, db_session, fighter_battle, combat_server_dice, monkeypatch, who):
    from tests.integration.test_weapon_dice_choice import active, choice
    session, actor, combat, headers = fighter_battle
    url, origin, waiting = await active(client, db_session, fighter_battle, combat_server_dice)
    await absent(db_session, session, combat, actor, who=who)
    from unittest.mock import Mock
    dice = Mock(side_effect=AssertionError('cancelled weapon choice cannot roll again'))
    monkeypatch.setattr('services.dnd_dice.random.randint', dice)
    command = choice(actor, combat, waiting['reaction_prompt'], 'gwf_reroll')
    command['gwf_dice'] = [1]
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['resolution'] == 'interrupted', result.text
    assert result.json()['weapon_dice_choice'] is None
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == result.json()
    replay = await client.post(url+'/damage-roll', headers=headers, json=origin)
    assert replay.status_code == 200 and replay.json()['resolution'] == 'interrupted', replay.text
    assert not dice.called
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not any(k in combat.turn_states[actor.id] for k in ('pending_attack', 'pending_weapon_dice'))
    assert session.game_state['enemies'][0]['hp_current'] == 1000


@pytest.mark.parametrize('who', ['actor', 'target'])
async def test_saved_spell_cancels_absence_without_slot_charge(client, db_session, spell_battle, who):
    session, caster, combat, headers, body = spell_battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await absent(db_session, session, combat, caster, who=who)
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == result.json()
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 3


@pytest.mark.parametrize('kind', ['legendary', 'lair'])
@pytest.mark.parametrize('who', ['actor', 'target'])
@pytest.mark.parametrize('status', STATUSES)
async def test_stale_boss_window_blocks_but_can_skip(client, db_session, battle, sample_character,
        boss_window_intent, kind, who, status):
    session, combat, headers, _, calls = battle
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    action = {'id': 'tail', 'name': 'Tail', 'attack_bonus': 5, 'damage_dice': '1d6', 'cost': 1}
    enemy.update(legendary_actions=[action], legendary_action_uses=3, legendary_action_uses_remaining=3,
        lair_actions=[action])
    session.game_state = state
    await db_session.commit()
    command = await boss_window_intent(session.id, kind,
        {'actor_id' if kind == 'legendary' else 'source_id': 'target', 'action_id': 'tail', 'target_id': sample_character.id}, declare=True)
    await absent(db_session, session, combat, sample_character,
        who='target' if who == 'actor' else 'actor', status=status)
    url = f'/game/combat/{session.id}/{kind}-action'
    result = await client.post(url, headers=headers, json=command)
    assert result.status_code == 409 and not calls, result.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['legendary_action_uses_remaining'] == 3
    assert 'lair_action_used_round' not in session.game_state
    skip = {k: command[k] for k in ('combat_id', 'window_id')}
    done = await client.post(url+'/skip', headers=headers, json=skip)
    assert done.status_code == 200, done.text
    assert (await client.post(url+'/skip', headers=headers, json=skip)).json() == done.json()


@pytest.mark.parametrize('family', ['ready', 'opportunity'])
@pytest.mark.parametrize('who', ['actor', 'target', 'present'])
async def test_reaction_attack_ignores_absent_source_or_mover(db_session, battle, sample_character, family, who):
    from services.combat_ready_action_service import build_ready_attack_payload, resolve_ready_actions_for_movement
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    from services.combat_service import CombatService
    session, combat, _, _, calls = battle
    combat.turn_states = {sample_character.id: {'ready_action': build_ready_attack_payload(
        actor_id=sample_character.id, actor_name=sample_character.name, target_id='target', target_name='Target')}}
    await db_session.commit()
    if who != 'present': await absent(db_session, session, combat, sample_character, who=who)
    if family == 'ready':
        result = await resolve_ready_actions_for_movement(db=db_session, session=session, combat=combat,
            moving_id='target', old_pos={'x': 6, 'y': 4}, new_pos={'x': 6, 'y': 5},
            combat_service=CombatService(), has_ally_adjacent_to=lambda *args: False)
    else:
        result = await resolve_opportunity_attacks(db=db_session, session=session, combat=combat,
            moving_id='target', old_pos={'x': 6, 'y': 5}, new_pos={'x': 8, 'y': 5}, positions=combat.entity_positions)
    assert bool(result) == (who == 'present')
    assert bool(calls) == (who == 'present')


async def test_cancelled_hit_requires_current_controller_after_handoff(client, db_session, battle,
        sample_character, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    session, combat, host, body, calls = battle
    url = f'/game/combat/{session.id}'
    hit = await client.post(url+'/attack-roll', headers=host, json=body)
    assert hit.status_code == 200 and hit.json()['hit'], hit.text
    command = {'pending_attack_id': hit.json()['pending_attack_id']}
    await absent(db_session, session, combat, sample_character)
    guest = User(id=str(uuid4()), username='absent-hit-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, sample_character, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=sample_character.id,
            role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/damage-roll', headers=host, json=command)).status_code == 403
    result = await client.post(url+'/damage-roll', headers=guest_headers, json=command)
    assert result.status_code == 200 and result.json()['resolution'] == 'interrupted', result.text
    await db_session.refresh(session)
    set_character_control(session, sample_character, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/damage-roll', headers=guest_headers, json=command)).status_code == 403
    replay = await client.post(url+'/damage-roll', headers=host, json=command)
    assert replay.status_code == 200 and replay.json()['resolution'] == 'interrupted', replay.text
    assert calls == [20]
