"""Commander, attacking companion, protector and defender own distinct choices."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_commanders_service import FRAME, PROMPT
from services.dnd_rules import calc_derived
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_commanders_strike import begin

pytestmark = pytest.mark.integration


async def prepare(client, db, fixture, *, commander_guard=False, ranged=False, mode='plain'):
    session, commander, ally, combat, _, host, guest = fixture
    url, body = await begin(client, db, fixture, declare=False)
    commander.known_spells, commander.prepared_spells, commander.concentration = [], [], None
    commander.derived = {**commander.derived, 'ac': 14}
    ally.concentration = None
    guard = Character(id=str(uuid4()), session_id=session.id, name='Shield guard', race='Human',
        char_class='Fighter', level=3, fighting_style='Protection',
        ability_scores=deepcopy(commander.ability_scores), hp_current=30,
        derived={**calc_derived('Fighter', 3, commander.ability_scores, fighting_style='Protection'), 'hp_max': 30, 'ac': 14},
        equipment={'shield': {'name': 'Shield', 'equipped': True}}, is_player=False, conditions=[], class_resources={})
    db.add(guard)
    await db.flush()
    set_character_control(session, guard, user_id=session.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id, guard.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': guard.id, 'name': guard.name}]
    combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 4, 'y': 6}}
    defender, protector = commander, guard
    if commander_guard:
        commander.fighting_style = 'Protection'
        commander.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
        defender, protector = guard, commander
    if ranged:
        ally.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
    if mode == 'advantage': defender.conditions = ['restrained']
    if mode == 'shield': defender.known_spells, defender.spell_slots = ['Shield'], {'1st': 2}
    if mode == 'concentration': defender.concentration = 'Bless'
    if mode == 'riposte':
        defender.class_resources = {**defender.class_resources, 'maneuvers_known': ['commanders', 'riposte']}
    if mode == 'both':
        commander.concentration = ally.concentration = 'Bless'
        commander.class_resources = {**commander.class_resources, 'temporary_hp': 5,
            'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    await db.commit()
    declared = await client.post(url + '/maneuver', headers=host, json=body)
    assert declared.status_code == 200, declared.text
    snapshot = (await client.get(url, headers=guest)).json()
    prompt = snapshot['turn_states'][ally.id][PROMPT]
    attack = {'character_id': ally.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'commanders_ranged' if ranged else 'commanders_melee', 'target_id': defender.id}
    return url, body, attack, declared.json(), protector, defender


def choice(character, combat, prompt, kind='protection'):
    return {'character_id': character.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': kind, 'target_id': prompt.get('attacker_id') or prompt.get('target_id')}


@pytest.mark.parametrize('kind', ['use', 'decline', 'advantage', 'ranged', 'commander_guard'])
async def test_commanded_attack_waits_before_dice_and_keeps_paid_resources(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, kind):
    from services.combat_direct_attack_service import svc
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, declared, protector, defender = await prepare(client, db_session, cross_ready,
        commander_guard=kind == 'commander_guard', ranged=kind == 'ranged', mode=kind)
    calls = []
    original = svc.resolve_melee_attack
    def observe(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    monkeypatch.setattr(svc, 'resolve_melee_attack', observe)
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    first = first.json()
    assert first['pending_save'] and first['awaiting_attack'] and first['reaction_prompt'] is None
    assert not first.get('dice_roll') and calls == []
    assert FRAME not in str(first)
    await db_session.refresh(combat)
    await db_session.refresh(commander)
    await db_session.refresh(ally)
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[commander.id]['attacks_forgone'] == 1
    assert combat.turn_states[ally.id]['reaction_used'] and combat.turn_states[ally.id]['attacks_made'] == 2
    if kind == 'ranged': assert ally.equipment['weapons'][0]['ammo'] == 3
    snapshot = (await client.get(url, headers=host)).json()
    prompt = snapshot['turn_states'][protector.id]['pending_protection']
    assert prompt['commanders_owner_id'] == commander.id and prompt['attacker_id'] == ally.id
    assert 'before_attack' in str(prompt)
    assert (await client.post(url + '/reaction', headers=guest, json=attack)).json() == first
    answer = choice(protector, combat, prompt, 'decline' if kind == 'decline' else 'protection')
    combat_server_dice(d20=[18, 2], damage=[4])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=host, json=answer) for _ in range(2)))
    assert all(item.status_code == 200 for item in replies), [item.text for item in replies]
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()['actor_state']['target_id'] == protector.id
    assert replies[0].json()['class_resources'] == protector.class_resources
    assert not replies[0].json()['pending_save'] and not replies[0].json()['awaiting_attack']
    assert replies[0].json()['combat_revision'] == first['combat_revision'] + 1
    root = (await client.post(url + '/reaction', headers=guest, json=attack)).json()
    roll = root['reaction_effect']['attack']
    assert len(calls) == 1 and roll['d20'] == (18 if kind in {'decline', 'advantage'} else 2)
    assert bool(roll.get('protection')) == (kind != 'decline')
    assert replies[0].json()['dice_roll']['result'] == roll['d20']
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    await db_session.refresh(defender)
    assert not combat.turn_states[commander.id].get(FRAME)
    assert not combat.turn_states[protector.id].get('pending_protection')
    assert bool(combat.turn_states[protector.id].get('reaction_used')) == (kind != 'decline')
    assert combat.turn_states[ally.id]['attacks_made'] == 2
    assert (defender.hp_current < 30) == (kind in {'decline', 'advantage'})
    if kind == 'ranged': assert ally.equipment['weapons'][0]['ammo'] == 2
    origin = (await client.post(url + '/maneuver', headers=host, json=body)).json()
    assert not origin['pending_save'] and not origin['awaiting_attack']


@pytest.mark.parametrize('mode', ['shield', 'concentration', 'riposte'])
async def test_guard_then_defender_reaction_updates_every_original_receipt(client, db_session, cross_ready,
        combat_server_dice, mode):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, mode=mode)
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
    answer = choice(protector, combat, prompt)
    combat_server_dice(d20=[1, 1] if mode == 'riposte' else [12, 12, 1], damage=[4])
    guarded = await client.post(url + '/reaction', headers=host, json=answer)
    assert guarded.status_code == 200, guarded.text
    assert guarded.json()['pending_save'] and not guarded.json()['awaiting_attack']
    prompt = guarded.json()['reaction_prompt']
    kind = {'shield': 'shield', 'concentration': 'indomitable', 'riposte': 'riposte'}[mode]
    assert prompt['reactor_character_id'] == defender.id
    combat_server_dice(d20=[20], damage=[4])
    result = await client.post(url + '/reaction', headers=host, json=choice(defender, combat, prompt, kind))
    assert result.status_code == 200, result.text
    assert not result.json()['pending_save']
    for suffix, request, headers in [('/reaction', attack, guest), ('/reaction', answer, host), ('/maneuver', body, host)]:
        replay = (await client.post(url + suffix, headers=headers, json=request)).json()
        assert not replay['pending_save'] and not replay['reaction_prompt'] and not replay['awaiting_attack']
        assert FRAME not in str(replay)
    await db_session.refresh(commander)
    assert commander.class_resources['superiority_dice_remaining'] == (2 if mode == 'riposte' else 3)


@pytest.mark.parametrize('phase', ['accept', 'guard'])
@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_accept_and_guard_commit_faults_preserve_one_attack(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, phase, stage):
    from services import combat_commanders_service as service
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, ranged=True)
    request, headers = attack, guest
    if phase == 'guard':
        first = await client.post(url + '/reaction', headers=guest, json=attack)
        assert first.status_code == 200, first.text
        prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
        request, headers = choice(protector, combat, prompt), host
    commit = service.commit_revisioned
    async def fail(db, current, **kwargs):
        if stage == 'after': await commit(db, current, **kwargs)
        raise RuntimeError('commanded Protection commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fail)
    combat_server_dice(d20=[18, 16], damage=[4])
    with pytest.raises(RuntimeError, match='commanded Protection commit fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(service, 'commit_revisioned', commit)
    await db_session.refresh(ally)
    await db_session.refresh(commander)
    await db_session.refresh(combat)
    assert commander.class_resources['superiority_dice_remaining'] == 3
    rolled = phase == 'guard' and stage == 'after'
    assert ally.equipment['weapons'][0]['ammo'] == (2 if rolled else 3)
    assert bool(combat.turn_states.get(protector.id, {}).get('reaction_used')) == rolled
    assert bool(combat.turn_states[ally.id].get('reaction_used')) == (phase == 'guard' or stage == 'after')
    recovered = await client.post(url + '/reaction', headers=headers, json=request)
    assert recovered.status_code == 200, recovered.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == recovered.json()
    if phase == 'accept':
        prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
        resolved = await client.post(url + '/reaction', headers=host, json=choice(protector, combat, prompt))
        assert resolved.status_code == 200, resolved.text
    await db_session.refresh(ally)
    await db_session.refresh(commander)
    await db_session.refresh(combat)
    assert ally.equipment['weapons'][0]['ammo'] == 2
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[commander.id]['attacks_forgone'] == 1
    assert combat.turn_states[ally.id]['attacks_made'] == 2


@pytest.mark.parametrize('invalid', ['incapacitated', 'ammo'])
async def test_invalidated_accepted_attack_cancels_without_retarget_or_stuck_frame(client, db_session,
        cross_ready, invalid):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, ranged=True)
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
    if invalid == 'incapacitated': ally.conditions = ['incapacitated']
    else: ally.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 0}]}
    await db_session.commit()
    reply = await client.post(url + '/reaction', headers=host, json=choice(protector, combat, prompt, 'decline'))
    assert reply.status_code == 200, reply.text
    assert not reply.json()['pending_save'] and not reply.json().get('dice_roll')
    root = (await client.post(url + '/reaction', headers=guest, json=attack)).json()
    assert root['reaction_effect']['resolution'] == 'interrupted'
    assert not root['reaction_effect']['attack_rolled'] and not root['awaiting_attack']
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    assert defender.hp_current == 30
    assert combat.turn_states[ally.id]['reaction_used']  # Acceptance was already committed.
    assert not combat.turn_states[commander.id].get(FRAME)
    assert not (await client.post(url + '/maneuver', headers=host, json=body)).json()['pending_save']


@pytest.mark.parametrize('reverse', [False, True])
async def test_guard_receipt_survives_both_concentration_owners(client, db_session, cross_ready,
        combat_server_dice, reverse):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, mode='both')
    await client.post(url + '/reaction', headers=guest, json=attack)
    prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
    answer = choice(protector, combat, prompt)
    combat_server_dice(d20=[18, 18, 1, 1], damage=[4])
    reply = await client.post(url + '/reaction', headers=host, json=answer)
    assert reply.status_code == 200 and reply.json()['pending_save'], reply.text
    owners = [(commander, host), (ally, guest)]
    if reverse: owners.reverse()
    for index, (owner, headers) in enumerate(owners):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][owner.id]['pending_indomitable']
        combat_server_dice(d20=[20], damage=[4])
        resolved = await client.post(url + '/reaction', headers=headers, json=choice(owner, combat, prompt, 'indomitable'))
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()['pending_save'] == (index == 0)
        saved_guard = (await client.post(url + '/reaction', headers=host, json=answer)).json()
        assert saved_guard['pending_save'] == (index == 0)
    root = (await client.post(url + '/reaction', headers=guest, json=attack)).json()
    incoming = root['reaction_effect']['incoming_attack']
    assert not incoming['concentration_check']['broke']
    assert not incoming['target_state']['retaliation']['concentration_check']['broke']
    assert not root['pending_save']


async def test_declined_guard_can_pass_to_next_guard_and_old_receipts_follow_shield(client, db_session,
        cross_ready, combat_server_dice):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, mode='shield')
    other = Character(id=str(uuid4()), session_id=session.id, name='Second guard', race='Human',
        char_class='Fighter', level=3, fighting_style='Protection', ability_scores=deepcopy(commander.ability_scores),
        hp_current=30, derived=deepcopy(protector.derived), equipment=deepcopy(protector.equipment),
        is_player=False, conditions=[], class_resources={})
    db_session.add(other)
    await db_session.flush()
    set_character_control(session, other, user_id=session.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id, protector.id, other.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name}]
    combat.entity_positions = {**combat.entity_positions, other.id: {'x': 3, 'y': 6}}
    await db_session.commit()
    await client.post(url + '/reaction', headers=guest, json=attack)
    prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
    first_choice = choice(protector, combat, prompt, 'decline')
    second = await client.post(url + '/reaction', headers=host, json=first_choice)
    assert second.status_code == 200 and second.json()['awaiting_attack'], second.text
    prompt = second.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == other.id
    second_choice = choice(other, combat, prompt)
    combat_server_dice(d20=[12, 12], damage=[4])
    used = await client.post(url + '/reaction', headers=host, json=second_choice)
    assert used.status_code == 200, used.text
    shield = await client.post(url + '/reaction', headers=host,
        json=choice(defender, combat, used.json()['reaction_prompt'], 'shield'))
    assert shield.status_code == 200 and not shield.json()['pending_save'], shield.text
    for answer in (first_choice, second_choice):
        replay = (await client.post(url + '/reaction', headers=host, json=answer)).json()
        assert not replay['pending_save'] and not replay['awaiting_attack'] and replay['reaction_prompt'] is None


async def test_control_transfer_private_guard_does_not_transfer_attack_choice(client, db_session,
        cross_ready, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services.ws_manager import ws_manager
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready)
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[commander.user_id, ally.user_id]))
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt'] is None
    prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(event) for _, event in events)
    assert all('pending_protection' not in str(event) for uid, event in events if uid == ally.user_id)
    answer = choice(protector, combat, prompt)
    assert (await client.post(url + '/reaction', headers=guest, json=answer)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, protector, user_id=ally.user_id)
    set_character_control(session, ally, user_id=commander.user_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest, json=attack)).status_code == 403
    assert (await client.post(url + '/reaction', headers=host, json={**attack, 'target_id': 'enemy'})).status_code == 409
    combat_server_dice(d20=[18, 18], damage=[4])
    final = await client.post(url + '/reaction', headers=guest, json=answer)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    root = (await client.post(url + '/reaction', headers=host, json=attack)).json()
    assert root['reaction_effect']['target_id'] == defender.id
    assert not root['pending_save']


async def test_ai_protector_applies_immediately_without_spending_companion_action(client, db_session,
        cross_ready, combat_server_dice):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready)
    set_character_control(session, protector, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[18, 2], damage=[4])
    reply = await client.post(url + '/reaction', headers=guest, json=attack)
    assert reply.status_code == 200, reply.text
    effect = reply.json()['reaction_effect']
    assert effect['attack']['protection']['automatic'] and effect['attack']['d20'] == 2
    assert not reply.json()['pending_save'] and not reply.json()['awaiting_attack']
    await db_session.refresh(combat)
    assert combat.turn_states[ally.id]['attacks_made'] == 2


async def test_removed_target_is_never_replaced_with_an_enemy(client, db_session, cross_ready):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, commander_guard=True)
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][protector.id]['pending_protection']
    target_id = defender.id
    await db_session.delete(defender)
    await db_session.commit()
    resolved = await client.post(url + '/reaction', headers=host, json=choice(protector, combat, prompt, 'decline'))
    assert resolved.status_code == 200, resolved.text
    assert not resolved.json()['pending_save']
    root = (await client.post(url + '/reaction', headers=guest, json=attack)).json()
    assert root['reaction_effect']['target_id'] == target_id
    assert not root['reaction_effect']['attack_rolled'] and root['reaction_effect']['resolution'] == 'interrupted'
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 30


async def test_invalid_ammunition_before_acceptance_leaves_decline_available(client, db_session, cross_ready):
    session, commander, ally, combat, _, host, guest = cross_ready
    url, body, attack, _, protector, defender = await prepare(client, db_session, cross_ready, ranged=True)
    ally.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 0}]}
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=guest, json=attack)
    assert rejected.status_code == 400, rejected.text
    await db_session.refresh(combat)
    assert not combat.turn_states[ally.id].get('reaction_used')
    assert PROMPT in combat.turn_states[ally.id]
    assert not combat.turn_states.get(protector.id, {}).get('pending_protection')
    declined = await client.post(url + '/reaction', headers=guest, json={**attack, 'reaction_type': 'decline'})
    assert declined.status_code == 200 and not declined.json()['pending_save'], declined.text
    await db_session.refresh(commander)
    assert commander.class_resources['superiority_dice_remaining'] == 3
