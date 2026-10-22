"""A missed two-step attack owns the full Riposte and its child decisions."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.combat_active_miss_service import FRAME
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def riposte_battle(db_session, active_battle, monkeypatch):
    session, guard, combat, _, ward, actor, _ = active_battle
    guard.fighting_style = 'Defense'
    ward.level, ward.subclass = 10, 'Battle Master'
    ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, ward.subclass), 'hp_max': 30, 'ac': 14}
    ward.class_resources = {'maneuvers_known': ['riposte'], 'superiority_dice_remaining': 3, 'indomitable_remaining': 1}
    ward.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    ward.known_spells, ward.prepared_spells = [], []
    set_character_control(session, ward, user_id=session.user_id)
    actor.class_resources = {'indomitable_remaining': 1}
    actor.level = 10
    actor.derived = {**calc_derived('Fighter', 10, actor.ability_scores), 'hp_max': 30, 'ac': 14}
    actor.known_spells, actor.prepared_spells = [], []
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return active_battle


async def begin(client, battle, dice):
    session, _, combat, headers, ward, actor, body = battle
    dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    first = first.json()
    assert not first['hit'] and first['pending_riposte'] and first['pending_save']
    assert FRAME not in str(first)
    snapshot = (await client.get(url, headers=headers)).json()
    assert FRAME not in str(snapshot)
    assert snapshot['turn_states'][actor.id]['pending_attack']['pending_riposte']
    assert snapshot['turn_states'][actor.id]['pending_attack_intent']['request_id'] == body['request_id']
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == first
    assert (await client.post(url + '/attack-roll', headers=headers, json={**body, 'request_id': 'next'})).status_code == 409
    assert (await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': first['pending_attack_id']})).status_code == 409
    return url, first, choice(ward, combat, first['reaction_prompt'], 'riposte')


@pytest.mark.parametrize('mode', ['hit', 'miss', 'critical', 'decline', 'surge', 'resource_lost'])
async def test_active_miss_retains_budget_and_one_counterattack(client, db_session, riposte_battle, combat_server_dice, mode):
    session, _, combat, headers, ward, actor, body = riposte_battle
    combat.turn_states = {ward.id: {**DEFAULT_TURN_STATE, 'attacks_made': 2, 'attacks_max': 2, 'action_used': True},
        actor.id: {**DEFAULT_TURN_STATE, 'attacks_made': 1, 'attacks_max': 2, 'additional_actions_remaining': int(mode == 'surge')}}
    await db_session.commit()
    url, first, request = await begin(client, riposte_battle, combat_server_dice)
    assert first['turn_state']['attacks_made'] == 2
    if mode == 'surge': assert first['turn_state']['additional_actions_remaining'] == 1
    if mode == 'resource_lost':
        await db_session.refresh(ward)
        ward.class_resources = {**ward.class_resources, 'superiority_dice_remaining': 0}
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 409
    if mode in {'decline', 'resource_lost'}: request['reaction_type'] = 'decline'
    combat_server_dice(d20=[1 if mode == 'miss' else 20 if mode == 'critical' else 15], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['pending_save'] and not result['pending_riposte'] and FRAME not in str(result)
    assert result['combat_revision'] == first['combat_revision'] + 1
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == result
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert not root['hit'] and not root['pending_save'] and not root['pending_riposte']
    assert '后续选择已完成' in root['narration']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert FRAME not in combat.turn_states[actor.id] and 'pending_attack' not in combat.turn_states[actor.id]
    assert combat.turn_states[ward.id]['attacks_made'] == 2
    assert combat.turn_states[ward.id]['action_used']
    assert ward.class_resources['superiority_dice_remaining'] == (3 if mode == 'decline' else 0 if mode == 'resource_lost' else 2)
    if mode not in {'decline', 'resource_lost'}:
        effect = result['reaction_effect']
        assert effect['attack']['hit'] == (mode != 'miss')
        assert actor.hp_current == 30 - effect['damage']
        if mode == 'critical': assert effect['riposte']['count'] == 2
    else: assert actor.hp_current == 30
    if mode == 'surge':
        assert root['turn_state']['attacks_made'] == 0 and not root['turn_state']['action_used']
        assert root['turn_state']['additional_actions_remaining'] == 0


@pytest.mark.parametrize('defense', ['shield', 'parry', 'decline'])
async def test_riposte_waits_for_original_attacker_defense_without_rerolling(client, db_session, riposte_battle, combat_server_dice, defense):
    _, _, combat, headers, ward, actor, body = riposte_battle
    actor.subclass = 'Battle Master'
    actor.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 3}
    actor.derived = {**calc_derived('Fighter', 10, actor.ability_scores, actor.subclass), 'hp_max': 30, 'ac': 14}
    actor.known_spells, actor.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[10], damage=[4, 3])
    waiting = await client.post(url + '/reaction', headers=headers, json=request)
    assert waiting.status_code == 200, waiting.text
    waiting = waiting.json()
    assert waiting['pending_riposte'] and waiting['reaction_effect']['awaiting_damage']
    assert waiting['reaction_effect']['damage'] is None
    await db_session.refresh(actor)
    assert actor.hp_current == 30
    prompt = waiting['reaction_prompt']
    assert prompt['reactor_character_id'] == actor.id and prompt['resolution_stage'] == 'before_damage'
    decision = choice(actor, combat, prompt, defense)
    combat_server_dice(d20=[2], damage=[3])
    completed = await client.post(url + '/reaction', headers=headers, json=decision)
    assert completed.status_code == 200, completed.text
    assert not completed.json()['pending_riposte']
    old = (await client.post(url + '/reaction', headers=headers, json=request)).json()
    effect = old['reaction_effect']
    assert not effect['awaiting_damage'] and effect['attack']['d20'] == 10
    assert '等待伤害' not in old['narration']
    assert effect['damage_roll'] == waiting['reaction_effect']['damage_roll']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.hp_current == 30 - effect['damage']
    assert (effect['damage'] == 0) == (defense == 'shield')
    assert ward.class_resources['superiority_dice_remaining'] == 2
    assert actor.spell_slots['1st'] == (1 if defense == 'shield' else 2)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if defense == 'parry' else 3)
    assert not (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['pending_riposte']


@pytest.mark.parametrize('mode', ['ranged', 'used', 'empty', 'unknown', 'far', 'incapacitated'])
async def test_ineligible_target_does_not_pause_an_active_miss(client, db_session, riposte_battle, combat_server_dice, mode):
    session, _, combat, headers, ward, actor, body = riposte_battle
    if mode == 'ranged':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        body['action_type'] = 'ranged'
    if mode == 'used': combat.turn_states = {**combat.turn_states, ward.id: {'reaction_used': True}}
    if mode == 'empty': ward.class_resources = {**ward.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'unknown': ward.class_resources = {**ward.class_resources, 'maneuvers_known': ['parry']}
    if mode == 'far':
        actor.equipment = {'weapons': [{'name': 'Halberd', 'equipped': True}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 8, 'y': 5}}
    if mode == 'incapacitated': ward.conditions = ['incapacitated']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    result = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert not result.json()['hit'] and not result.json()['pending_riposte'] and not result.json()['pending_save']
    await db_session.refresh(combat)
    assert FRAME not in combat.turn_states[actor.id]


async def test_two_controllers_private_choices_transfer_and_original_receipt_ownership(client, db_session,
        riposte_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = riposte_battle
    guest = User(id=str(uuid4()), username='active-riposte-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    actor.is_player, actor.user_id = True, guest.id
    actor.known_spells, actor.spell_slots = ['Shield'], {'1st': 2}
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    miss = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert miss.status_code == 200 and miss.json()['pending_riposte'], miss.text
    assert miss.json()['reaction_prompt'] is None
    prompt = (await client.get(url, headers=host)).json()['turn_states'][ward.id]['pending_riposte']
    request = choice(ward, combat, prompt, 'riposte')
    assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 403
    combat_server_dice(d20=[10], damage=[3])
    hit = await client.post(url + '/reaction', headers=host, json=request)
    assert hit.status_code == 200 and hit.json()['pending_riposte'], hit.text
    assert hit.json()['reaction_prompt'] is None
    host_snapshot = (await client.get(url, headers=host)).json()['turn_states'][actor.id]
    assert 'pending_attack_intent' not in host_snapshot and 'pending_attack_reaction' not in host_snapshot
    snapshot = (await client.get(url, headers=guest_headers)).json()
    defense = choice(actor, combat, snapshot['turn_states'][actor.id]['pending_attack_reaction'], 'shield')
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    assert all(not data.get('reaction_prompt') or data['reaction_prompt']['reactor_character_id'] == actor.id
        for uid, data in events if uid == guest.id)
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=defense)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=defense)
    assert done.status_code == 200 and not done.json()['pending_riposte'], done.text
    assert (await client.post(url + '/attack-roll', headers=guest_headers, json=body)).status_code == 403
    root = await client.post(url + '/attack-roll', headers=host, json=body)
    assert root.status_code == 200 and root.json()['actor_state']['hp_current'] == 30, root.text
    assert not root.json()['pending_save']


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_original_miss_commit_fault_keeps_one_saved_trigger(client, db_session, riposte_battle, combat_server_dice, monkeypatch, stage):
    import api.combat.attack_rolls as parent
    session, _, combat, headers, ward, actor, body = riposte_battle
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    original = parent.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('original miss fault')
    monkeypatch.setattr(parent, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='original miss fault'):
        await client.post(url + '/attack-roll', headers=headers, json=body)
    monkeypatch.setattr(parent, 'commit_revisioned', original)
    result = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['pending_riposte'], result.text
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == result.json()
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.turn_states[actor.id]['attacks_made'] == 1 and ward.class_resources['superiority_dice_remaining'] == 3


@pytest.mark.parametrize('mode', ['downed', 'victory'])
async def test_riposte_outcome_follows_existing_life_rules_after_parent_and_replays(client, db_session, riposte_battle, combat_server_dice, mode):
    session, _, _, headers, _, actor, body = riposte_battle
    session.player_character_id = actor.id
    actor.hp_current = 1
    await db_session.commit()
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    if mode == 'victory':
        await db_session.refresh(session)
        session.game_state = {**session.game_state, 'enemies': [{**item, 'hp_current': 0} for item in session.game_state['enemies']]}
        await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    result = await client.post(url + '/reaction', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert result.json()['combat_over'] == (mode == 'victory')
    assert result.json()['outcome'] == ('victory' if mode == 'victory' else None)
    await db_session.refresh(actor)
    assert actor.hp_current == 0
    assert not result.json()['pending_riposte']
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == result.json()
    root = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['combat_over'] == (mode == 'victory')


@pytest.mark.parametrize('field,value', [('target_id', 'wrong'), ('pending_reaction_id', 'wrong'),
    ('combat_id', 'wrong'), ('pending_spell_id', 'wrong')])
async def test_tampered_choice_cannot_pay_or_unlock_miss(client, db_session, riposte_battle, combat_server_dice, field, value):
    _, _, combat, headers, ward, actor, _ = riposte_battle
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    rejected = await client.post(url + '/reaction', headers=headers, json={**request, field: value})
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.class_resources['superiority_dice_remaining'] == 3 and FRAME in combat.turn_states[actor.id]


async def test_concurrent_riposte_requests_commit_one_revision_and_hit(client, db_session, riposte_battle, combat_server_dice):
    import asyncio
    _, _, _, headers, ward, actor, _ = riposte_battle
    url, first, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[15], damage=[3])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [result.text for result in results]
    assert results[0].json() == results[1].json()
    assert results[0].json()['combat_revision'] == first['combat_revision'] + 1
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert ward.class_resources['superiority_dice_remaining'] == 2
    assert actor.hp_current == 30 - results[0].json()['reaction_effect']['damage']


async def test_later_rebuke_concentration_cannot_replace_original_armor_check(client, db_session, riposte_battle, combat_server_dice):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    _, _, combat, headers, ward, actor, _ = riposte_battle
    ward.level = 17
    ward.derived = {**calc_derived('Fighter', 17, ward.ability_scores, ward.subclass), 'hp_max': 30}
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 2}
    ward.concentration = 'Bless'
    actor.known_spells, actor.spell_slots = ['Hellish Rebuke'], {'1st': 2}
    apply_armor_of_agathys_to_character(actor, spell_level=1)
    await db_session.commit()
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[15, 1], damage=[3])
    hit = await client.post(url + '/reaction', headers=headers, json=request)
    assert hit.status_code == 200, hit.text
    async def select_save(kind):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
        result = await client.post(url + '/reaction', headers=headers, json={'character_id': ward.id,
            'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind,
            'target_id': ward.id})
        assert result.status_code == 200, result.text
        return result.json()
    combat_server_dice(d20=[20], damage=[3])
    await select_save('indomitable')
    original = (await client.post(url + '/reaction', headers=headers, json=request)).json()
    armor_check = deepcopy(original['reaction_effect']['incoming_attack']['target_state']['retaliation']['concentration_check'])
    after = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_attack_reaction']
    combat_server_dice(d20=[1], damage=[4])
    rebuke = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, after, 'hellish_rebuke'))
    assert rebuke.status_code == 200, rebuke.text
    await select_save('decline')
    combat_server_dice(d20=[20], damage=[3])
    done = await select_save('indomitable')
    assert not done['pending_riposte']
    final = (await client.post(url + '/reaction', headers=headers, json=request)).json()
    assert final['reaction_effect']['incoming_attack']['target_state']['retaliation']['concentration_check'] == armor_check
    await db_session.refresh(ward)
    assert ward.concentration == 'Bless' and ward.class_resources['indomitable_remaining'] == 0


@pytest.mark.parametrize('first', ['actor', 'ward'])
async def test_riposte_and_armor_keep_both_concentration_decisions(client, db_session, riposte_battle, combat_server_dice, first):
    _, _, combat, headers, ward, actor, body = riposte_battle
    actor.concentration = ward.concentration = 'Bless'
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    apply_armor_of_agathys_to_character(actor, spell_level=1)
    await db_session.commit()
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert response.json()['pending_riposte']
    snapshot = (await client.get(url, headers=headers)).json()
    for entity in (actor, ward): assert snapshot['turn_states'][entity.id]['pending_indomitable']
    hp = {}
    for entity in (actor, ward):
        await db_session.refresh(entity)
        hp[entity.id] = entity.hp_current
    ordered = (actor, ward) if first == 'actor' else (ward, actor)
    decisions = []
    for index, entity in enumerate(ordered):
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][entity.id]['pending_indomitable']
        decision = {'character_id': entity.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
            'reaction_type': 'indomitable', 'target_id': entity.id}
        combat_server_dice(d20=[20], damage=[3])
        done = await client.post(url + '/reaction', headers=headers, json=decision)
        assert done.status_code == 200, done.text
        assert done.json()['pending_riposte'] == (index == 0)
        decisions.append(decision)
    for entity in (actor, ward):
        await db_session.refresh(entity)
        assert entity.hp_current == hp[entity.id] and entity.concentration == 'Bless'
        assert entity.class_resources['indomitable_remaining'] == 0
    for decision in [request, *decisions]:
        replay = (await client.post(url + '/reaction', headers=headers, json=decision)).json()
        assert not replay['pending_riposte'] and not replay['pending_save']
    root = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert not root['pending_save'] and root['actor_state']['hp_current'] == actor.hp_current


async def test_after_damage_rebuke_save_joins_the_original_miss(client, db_session, riposte_battle, combat_server_dice):
    _, _, combat, headers, ward, actor, body = riposte_battle
    actor.known_spells, actor.spell_slots = ['Hellish Rebuke'], {'1st': 2}
    await db_session.commit()
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[15], damage=[3])
    hit = await client.post(url + '/reaction', headers=headers, json=request)
    assert hit.status_code == 200, hit.text
    after = hit.json()['reaction_prompt']
    assert after['resolution_stage'] == 'after_damage'
    rebuke = choice(actor, combat, after, 'hellish_rebuke')
    combat_server_dice(d20=[1], damage=[4])
    fire = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert fire.status_code == 200, fire.text
    assert fire.json()['pending_riposte']
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    combat_server_dice(d20=[20], damage=[4])
    done = await client.post(url + '/reaction', headers=headers, json={'character_id': ward.id, 'combat_id': combat.id,
        'reaction_type': 'indomitable', 'target_id': ward.id, 'pending_reaction_id': prompt['pending_reaction_id']})
    assert done.status_code == 200 and not done.json()['pending_riposte'], done.text
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.spell_slots['1st'] == 1 and ward.hp_current == 26
    assert not (await client.post(url + '/reaction', headers=headers, json=rebuke)).json()['pending_save']
    assert not (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['pending_riposte']


async def test_riposte_miss_can_trigger_original_attackers_own_riposte(client, db_session, riposte_battle, combat_server_dice):
    _, _, combat, headers, ward, actor, body = riposte_battle
    actor.subclass = 'Battle Master'
    actor.class_resources = {'maneuvers_known': ['riposte'], 'superiority_dice_remaining': 3}
    actor.derived = {**calc_derived('Fighter', 10, actor.ability_scores, actor.subclass), 'hp_max': 30}
    await db_session.commit()
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[3])
    missed = await client.post(url + '/reaction', headers=headers, json=request)
    assert missed.status_code == 200, missed.text
    prompt = missed.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == actor.id and prompt['trigger'] == 'melee_attack_missed'
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'riposte'))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert actor.hp_current == 30 and ward.hp_current < 30
    assert actor.class_resources['superiority_dice_remaining'] == ward.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['attacks_made'] == 1
    assert not (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['pending_riposte']


@pytest.mark.parametrize('decision', ['decline', 'precision_attack', 'precision_hit'])
async def test_precision_choice_finishes_before_riposte_offer(client, db_session, riposte_battle, combat_server_dice, decision):
    session, _, combat, headers, ward, actor, body = riposte_battle
    actor.subclass = 'Battle Master'
    actor.class_resources = {'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3}
    actor.derived = {**calc_derived('Fighter', 10, actor.ability_scores, actor.subclass), 'hp_max': 30}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[2], damage=[8 if decision == 'precision_hit' else 1])
    miss = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert miss.status_code == 200 and miss.json()['pending_maneuver'] and not miss.json()['pending_riposte'], miss.text
    prompt = miss.json()['reaction_prompt']
    request = {'character_id': actor.id, 'combat_id': combat.id, 'target_id': ward.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'precision_attack' if decision == 'precision_hit' else decision}
    response = await client.post(url + '/reaction', headers=headers, json=request)
    if decision == 'precision_hit':
        assert response.status_code == 200 and response.json()['hit'] and not response.json()['pending_riposte'], response.text
        await db_session.refresh(combat)
        assert FRAME not in combat.turn_states[actor.id] and 'pending_riposte' not in combat.turn_states.get(ward.id, {})
        return
    assert response.status_code == 200 and response.json()['pending_riposte'], response.text
    decline = choice(ward, combat, response.json()['reaction_prompt'], 'decline')
    done = await client.post(url + '/reaction', headers=headers, json=decline)
    assert done.status_code == 200 and not done.json()['pending_riposte'], done.text
    assert not (await client.post(url + '/reaction', headers=headers, json=request)).json()['pending_save']


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_riposte_commit_fault_retries_damage_and_resources_once(client, db_session, riposte_battle, combat_server_dice, monkeypatch, stage):
    import services.combat_active_miss_service as parent
    _, _, _, headers, ward, actor, _ = riposte_battle
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[15], damage=[3])
    original = parent.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('active miss fault')
    monkeypatch.setattr(parent, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='active miss fault'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(parent, 'commit_revisioned', original)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert ward.class_resources['superiority_dice_remaining'] == 2
    assert actor.hp_current == 30 - done.json()['reaction_effect']['damage']


@pytest.mark.parametrize('kind', ['protection', 'decline'])
async def test_guard_before_riposte_uses_same_parent_and_original_dice(client, db_session, riposte_battle, combat_server_dice, kind):
    _, guard, combat, headers, ward, _, body = riposte_battle
    url, _, request = await begin(client, riposte_battle, combat_server_dice)
    guard.fighting_style = 'Protection'
    guard.derived = {**calc_derived('Fighter', 3, guard.ability_scores, 'Champion', fighting_style='Protection'), 'hp_max': 30}
    await db_session.commit()
    waiting = await client.post(url + '/reaction', headers=headers, json=request)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['awaiting_attack'] and waiting.json()['pending_riposte']
    combat_server_dice(d20=[15, 14], damage=[3])
    decision = choice(guard, combat, waiting.json()['reaction_prompt'], kind)
    done = await client.post(url + '/reaction', headers=headers, json=decision)
    assert done.status_code == 200 and not done.json()['pending_riposte'], done.text
    replay = (await client.post(url + '/reaction', headers=headers, json=request)).json()
    assert replay['reaction_effect']['attack']['d20'] == (14 if kind == 'protection' else 15)
    assert not replay['pending_save']
    await db_session.refresh(ward)
    assert ward.class_resources['superiority_dice_remaining'] == 2
    assert not (await client.post(url + '/attack-roll', headers=headers, json=body)).json()['pending_riposte']
