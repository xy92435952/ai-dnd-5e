"""Already-settled active damage survives concentration decisions and reconnects."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_active_aftermath_service import FRAME
from services.combat_concentration_effect_service import track_concentration_condition
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle, attack  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def concentration_battle(db_session, damage_battle):
    from services.character_control_service import set_character_control
    session, _, combat, _, ward, _, _ = damage_battle
    set_character_control(session, ward, user_id=session.user_id)
    ward.class_resources = {'indomitable_remaining': 1}
    ward.concentration = 'Web'
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(conditions=['restrained'], condition_durations={'restrained': 10})
    track_concentration_condition(enemies[0], 'restrained', caster_id=ward.id, spell_name='Web', condition_preexisting=False)
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    return damage_battle


def decision(actor, combat, prompt, kind='indomitable'):
    return {'character_id': actor.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': kind, 'target_id': actor.id}


@pytest.mark.parametrize('defense,kind,held', [
    (False, 'indomitable', False), (False, 'decline', False), (True, 'indomitable', False),
    (True, 'decline', False), (False, 'decline', True), (False, 'indomitable', True)])
async def test_damage_is_paid_before_choice_and_receipts_follow_the_same_save(client, db_session,
        concentration_battle, combat_server_dice, monkeypatch, defense, kind, held):
    session, _, combat, headers, ward, actor, body = concentration_battle
    if defense:
        ward.class_resources = {**ward.class_resources, 'superiority_dice_remaining': 4, 'maneuvers_known': ['parry']}
    if held:
        from services.combat_ready_action_service import build_ready_spell_payload
        ward.concentration = '准备法术: 魔法飞弹'
        combat.turn_states = {**combat.turn_states, ward.id: {'ready_action': build_ready_spell_payload(
            actor_id=ward.id, actor_name=ward.name, target_id=actor.id, target_name=actor.name,
            spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True, slot_key='1st',
            slots_remaining=0, concentration_spell_name=ward.concentration)}}
    await db_session.commit()
    import services.combat_attack_damage_service as damage_service
    rolled = Mock(wraps=damage_service.roll_pending_damage)
    monkeypatch.setattr(damage_service, 'roll_pending_damage', rolled)
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    url = f'/game/combat/{session.id}'
    previous = None
    if defense:
        previous = choice(ward, combat, waiting['reaction_prompt'], 'parry')
        combat_server_dice(d20=[1], damage=[1])
        selected = await client.post(url + '/reaction', headers=headers, json=previous)
        assert selected.status_code == 200, selected.text
        assert selected.json()['pending_concentration']
        waiting = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert waiting['pending_concentration'] and waiting['pending_save'] and not waiting['pending_damage']
    assert waiting['total_damage'] > 0 and FRAME not in str(waiting)
    await db_session.refresh(ward)
    hp, spell = ward.hp_current, ward.concentration
    assert hp == 30 - waiting['total_damage'] and spell
    snapshot = (await client.get(url, headers=headers)).json()
    assert FRAME not in str(snapshot)
    assert snapshot['turn_states'][actor.id]['pending_attack']['pending_concentration']
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    assert (await client.post(url + '/attack-roll', headers=headers, json={**body, 'request_id': 'new-attack'})).status_code == 409
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == waiting
    answer = decision(ward, combat, prompt, kind)
    combat_server_dice(d20=[20])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert done['combat_revision'] == waiting['combat_revision'] + 1
    assert not done['pending_save'] and done['attack_roll_resumed'] and FRAME not in str(done)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == hp and rolled.call_count == 1
    assert ward.concentration == (spell if kind == 'indomitable' else None)
    assert ward.class_resources['indomitable_remaining'] == (0 if kind == 'indomitable' else 1)
    assert bool(combat.turn_states[ward.id].get('reaction_used')) == defense
    assert FRAME not in str(combat.turn_states) and 'pending_attack' not in combat.turn_states[actor.id]
    if held:
        assert bool(combat.turn_states[ward.id].get('ready_action')) == (kind == 'indomitable')
        if kind == 'decline': assert done['target_state']['ready_action_failed']['reason'] == 'concentration_lost'
    else:
        assert ('restrained' in session.game_state['enemies'][0]['conditions']) == (kind == 'indomitable')
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['damage_rolls'] == waiting['damage_rolls'] and root['total_damage'] == waiting['total_damage']
    assert not root['pending_concentration'] and root['target_state']['concentration'] == ward.concentration
    assert root['concentration_check']['broke'] == (kind == 'decline')
    if previous:
        old = (await client.post(url + '/reaction', headers=headers, json=previous)).json()
        assert not old['pending_save'] and old['target_state']['concentration'] == ward.concentration


@pytest.mark.parametrize('first', ['target', 'source'])
async def test_armor_retaliation_both_saves_can_finish_in_either_order(client, db_session,
        concentration_battle, combat_server_dice, first):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    session, _, combat, headers, ward, actor, _ = concentration_battle
    apply_armor_of_agathys_to_character(ward, spell_level=2)
    actor.concentration, actor.class_resources = 'Bless', {'indomitable_remaining': 1}
    actor.derived = {**actor.derived, 'resistances': ['cold']}
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    url = f'/game/combat/{session.id}'
    assert waiting['pending_concentration'] and waiting['target_state']['retaliation']['damage'] == 5
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert actor.hp_current == 25 and ward.hp_current == 30
    order = [ward, actor] if first == 'target' else [actor, ward]
    requests = []
    for i, current in enumerate(order):
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][current.id]['pending_indomitable']
        answer = decision(current, combat, prompt)
        requests.append(answer)
        combat_server_dice(d20=[20])
        done = await client.post(url + '/reaction', headers=headers, json=answer)
        assert done.status_code == 200, done.text
        assert done.json()['pending_save'] == (i == 0)
        root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
        assert root['pending_concentration'] == (i == 0)
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.hp_current == 25 and ward.hp_current == 30
    assert actor.concentration == 'Bless' and ward.concentration == 'Web'
    assert root['concentration_check']['indomitable'] and root['target_state']['retaliation']['concentration_check']['indomitable']
    for answer in requests:
        old = await client.post(url + '/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and not old.json()['pending_save']


@pytest.mark.parametrize('phase,stage', [('damage', 'before'), ('damage', 'after'), ('choice', 'before'), ('choice', 'after')])
async def test_commit_failures_keep_damage_and_reroll_once(client, db_session, concentration_battle,
        combat_server_dice, monkeypatch, phase, stage):
    import api.combat.attack_rolls as rolls
    import services.combat_active_aftermath_service as aftermath
    session, _, combat, headers, ward, _, _ = concentration_battle
    combat_server_dice(d20=[10, 1], damage=[8])
    url = f'/game/combat/{session.id}'
    if phase == 'damage':
        hit = await attack(client, concentration_battle)
        request, suffix, module = {'pending_attack_id': hit['pending_attack_id']}, '/damage-roll', rolls
    else:
        waiting, _ = await roll_damage(client, concentration_battle)
        request, suffix, module = decision(ward, combat, waiting['reaction_prompt']), '/reaction', aftermath
        combat_server_dice(d20=[20])
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('active concentration commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='active concentration commit fault'):
        await client.post(url + suffix, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    result = await client.post(url + suffix, headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post(url + suffix, headers=headers, json=request)).json() == result.json()
    await db_session.refresh(ward)
    assert ward.hp_current == 25
    assert ward.class_resources['indomitable_remaining'] == (1 if phase == 'damage' else 0)


@pytest.mark.parametrize('mode', ['success', 'no_resource', 'unconscious', 'zero', 'ai'])
async def test_no_unnecessary_player_window(client, db_session, concentration_battle, combat_server_dice, mode):
    from services.character_control_service import set_character_control
    session, _, combat, _, ward, _, _ = concentration_battle
    if mode == 'no_resource': ward.class_resources = {'indomitable_remaining': 0}
    if mode == 'unconscious': ward.hp_current = 1
    if mode == 'zero': ward.derived = {**ward.derived, 'immunities': ['slashing']}
    if mode == 'ai': set_character_control(session, ward, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[10, 20] if mode == 'success' else [10, 1, 20], damage=[8])
    result, _ = await roll_damage(client, concentration_battle)
    assert not result['pending_concentration']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert bool(ward.concentration) == (mode in {'success', 'zero', 'ai'})
    assert FRAME not in str(combat.turn_states)
    if mode == 'ai': assert ward.class_resources['indomitable_remaining'] == 0


async def test_current_controllers_own_private_saves_and_root_receipts(client, db_session,
        concentration_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = concentration_battle
    guest = User(id=str(uuid4()), username='active-concentration-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    actor.is_player, actor.user_id = True, guest.id
    set_character_control(session, actor, user_id=guest.id)
    set_character_control(session, ward, user_id=sample_user.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[10, 1], damage=[8])
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert hit.status_code == 200, hit.text
    request = {'pending_attack_id': hit.json()['pending_attack_id']}
    waiting = await client.post(url + '/damage-roll', headers=guest_headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_concentration']
    assert waiting.json()['reaction_prompt'] is None and FRAME not in str(waiting.json())
    snapshot = (await client.get(url, headers=host)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    answer = decision(ward, combat, prompt)
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.post(url + '/damage-roll', headers=host, json=request)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert all(FRAME not in str(data) for _, data in events)
    assert all('pending_indomitable' not in str(data) for uid, data in events if uid == guest.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=guest.id)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20])
    done = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200, done.text
    assert FRAME not in str(done.json())
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=request)).status_code == 403
    root = (await client.post(url + '/damage-roll', headers=host, json=request)).json()
    assert not root['pending_save'] and root['damage_rolls'] == waiting.json()['damage_rolls']
    assert root['target_state']['concentration'] == 'Web'


@pytest.mark.parametrize('mode', ['resource_lost', 'wrong_target', 'wrong_combat', 'wrong_trigger'])
async def test_refused_choice_does_not_lose_the_decline_path(client, db_session,
        concentration_battle, combat_server_dice, mode):
    from uuid import uuid4
    session, _, combat, headers, ward, _, _ = concentration_battle
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    answer = decision(ward, combat, waiting['reaction_prompt'])
    wrong = deepcopy(answer)
    if mode == 'resource_lost':
        await db_session.refresh(ward)
        ward.class_resources = {'indomitable_remaining': 0}
        await db_session.commit()
    else:
        wrong[{'wrong_target': 'target_id', 'wrong_combat': 'combat_id', 'wrong_trigger': 'pending_reaction_id'}[mode]] = str(uuid4())
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[20])
    refused = await client.post(url + '/reaction', headers=headers, json=wrong)
    assert refused.status_code == (400 if mode == 'resource_lost' else 409), refused.text
    await db_session.refresh(ward)
    assert ward.class_resources['indomitable_remaining'] == (0 if mode == 'resource_lost' else 1)
    done = await client.post(url + '/reaction', headers=headers, json={**answer, 'reaction_type': 'decline'})
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert not root['pending_concentration'] and root['target_state']['concentration'] is None


async def test_combat_cleanup_waits_for_the_last_concentration_choice(client, db_session,
        concentration_battle, combat_server_dice):
    from sqlalchemy import select
    from models import CombatState
    session, _, combat, headers, ward, _, _ = concentration_battle
    # The original attack's aftermath remains authoritative even when there are no living enemies.
    session.game_state = {**session.game_state, 'enemies': [{**enemy, 'hp_current': 0} for enemy in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    assert waiting['pending_concentration'] and not waiting['combat_over']
    url = f'/game/combat/{session.id}'
    combat_id = combat.id
    combat_server_dice(d20=[20])
    answer = decision(ward, combat, waiting['reaction_prompt'])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert await db_session.scalar(select(CombatState).where(CombatState.id == combat_id)) is None
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['combat_over'] and not root['pending_save']
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()


async def test_action_surge_queue_opens_only_after_concentration_finishes(client, db_session,
        concentration_battle, combat_server_dice):
    session, _, combat, headers, ward, actor, _ = concentration_battle
    # The next hit consumes the last attack of this action; one extra action is queued.
    combat.turn_states = {**combat.turn_states, actor.id: {'attacks_made': 1, 'attacks_max': 2,
        'action_used': False, 'additional_actions_remaining': 1}}
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    assert waiting['pending_concentration']
    await db_session.refresh(combat)
    state = combat.turn_states[actor.id]
    assert state['attacks_made'] == 2 and state['additional_actions_remaining'] == 1 and state['action_used']
    url = f'/game/combat/{session.id}'
    done = await client.post(url + '/reaction', headers=headers,
        json=decision(ward, combat, waiting['reaction_prompt'], 'decline'))
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['turn_state']['attacks_made'] == 0 and not root['turn_state']['action_used']
    assert root['turn_state']['additional_actions_remaining'] == 0
    assert root['turn_state']['attacks_previous_actions'] == 2


async def test_retaliation_knockout_ends_source_concentration_without_a_reroll(client, db_session,
        concentration_battle, combat_server_dice):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    session, _, combat, headers, ward, actor, _ = concentration_battle
    apply_armor_of_agathys_to_character(ward, spell_level=2)
    actor.hp_current, actor.concentration, actor.class_resources = 1, 'Bless', {'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.hp_current == 0 and actor.concentration is None
    assert not combat.turn_states[actor.id].get('pending_indomitable')
    assert waiting['target_state']['retaliation']['concentration_check']['automatic']
    url = f'/game/combat/{session.id}'
    done = await client.post(url + '/reaction', headers=headers,
        json=decision(ward, combat, waiting['reaction_prompt'], 'decline'))
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert not root['pending_save'] and root['actor_state']['hp_current'] == 0


async def test_maneuver_movement_is_offered_once_after_the_saved_concentration(client, db_session,
        concentration_battle, combat_server_dice):
    session, guard, combat, headers, ward, actor, _ = concentration_battle
    actor.subclass = 'Battle Master'
    actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['maneuvering']}
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[3])
    hit = await attack(client, concentration_battle)
    url = f'/game/combat/{session.id}'
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': actor.id, 'combat_id': combat.id, 'target_id': guard.id,
        'reaction_type': 'maneuvering_attack', 'pending_reaction_id': hit['reaction_prompt']['pending_reaction_id']})
    assert selected.status_code == 200, selected.text
    request = {'pending_attack_id': hit['pending_attack_id']}
    waiting = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_concentration'], waiting.text
    await db_session.refresh(combat)
    assert not any(state.get('pending_maneuver_move') for state in combat.turn_states.values())
    answer = decision(ward, combat, waiting.json()['reaction_prompt'], 'decline')
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['pending_movement'], done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['pending_movement'] and not root['pending_concentration']
    await db_session.refresh(combat)
    prompt = combat.turn_states[guard.id]['pending_maneuver_move']
    move = {'character_id': guard.id, 'combat_id': combat.id, 'target_id': ward.id,
        'reaction_type': 'decline', 'pending_reaction_id': prompt['pending_reaction_id']}
    declined = await client.post(url + '/reaction', headers=headers, json=move)
    assert declined.status_code == 200, declined.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert not root['pending_movement'] and not root['pending_save']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
