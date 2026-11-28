"""AI spell roots share nested Counterspell costs, continuations and recovery."""
import asyncio
from copy import deepcopy

import pytest
from uuid import uuid4

from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_stoneskin import internal_stoneskin  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, react, prompt

pytestmark = pytest.mark.integration


@pytest.fixture
async def counter_battle(db_session, ai_shield_battle):
    from services.character_control_service import set_character_control
    session, combat, headers, ward, decision = ai_shield_battle
    ward.level, ward.char_class = 7, 'Wizard'
    ward.derived = calc_derived('Wizard', 7, ward.ability_scores, None)
    ward.known_spells = ward.prepared_spells = ['Counterspell', 'Shield']
    ward.spell_slots = {'1st': 3, '3rd': 2, '4th': 1}
    set_character_control(session, ward, user_id=session.user_id)
    decision.return_value['action_name'] = '魔法飞弹'
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(char_class='Wizard', level=7, equipment={}, class_resources={},
        known_spells=['Magic Missile'], spell_slots={'1st': 2, '3rd': 2, '4th': 1})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    return session, combat, headers, ward, decision


def root(combat):
    return {'combat_id': str(combat.id), 'expected_turn_token': '1:0:target'}


async def begin(client, battle):
    s, combat, headers, ward, _ = battle
    response = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert response.status_code == 200, response.text
    assert response.json()['pending_save'] and '反制' in response.json()['narration'], response.text
    return await prompt(client, s, ward, headers)


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_paid_ai_cast_nested_counter_and_parent_replay(client, db_session, counter_battle, nested, reply):
    s, combat, headers, ward, decision = counter_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    if nested:
        s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
            'known_spells': ['Magic Missile', 'Counterspell'], 'prepared_spells': ['Counterspell']}]}
    await db_session.commit()
    first = await begin(client, counter_battle)
    for obj in (s, combat, ward): await db_session.refresh(obj)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert ward.hp_current == 100 and combat.current_turn_index == 0
    assert combat.turn_states['target']['action_used']
    again = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert again.status_code == 200 and again.json()['pending_save']
    payload = choice(ward, combat, first, reply, **({'spell_slot_level': 4} if reply == 'counterspell' else {}))
    a, b = await asyncio.gather(*(client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    result = a.json()
    assert result['damage'] == b.json()['damage']
    for obj in (s, combat, ward): await db_session.refresh(obj)
    # Enemy may use a 4th-level counter against the player's 4th-level counter.
    assert (result['damage'] == 0) == (reply == 'counterspell' and not nested)
    assert ward.hp_current == 100 - result['damage']
    assert ward.spell_slots['4th'] == int(reply != 'counterspell')
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert s.game_state['enemies'][0]['spell_slots']['4th'] == int(not (nested and reply == 'counterspell'))
    assert combat.current_turn_index == 1 and not read_gameplay_state(s).adjudication.instant_counter_windows
    final = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert final.status_code == 200 and final.json()['damage'] == result['damage'], final.text
    assert decision.await_count == 1


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_counter_choice_fault_rolls_back_or_replays_once(client, db_session, counter_battle, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import instant_counterspell_service as service
    s, combat, headers, ward, _ = counter_battle
    first = await begin(client, counter_battle)
    payload = choice(ward, combat, first, spell_slot_level=4)
    original_continue, original_commit = service.continue_cast, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await original_continue(*args, **kwargs)
        raise RuntimeError('injected counter effect')
    async def fail_commit(instance):
        if fault == 'after_commit': await original_commit(instance)
        raise RuntimeError('injected counter commit')
    with monkeypatch.context() as patch:
        if fault == 'effect': patch.setattr(service, 'continue_cast', fail_effect)
        else: patch.setattr(AsyncSession, 'commit', fail_commit)
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    await db_session.rollback()
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert ward.spell_slots['4th'] == int(fault != 'after_commit')
    assert combat.current_turn_index == int(fault == 'after_commit')
    assert len(read_gameplay_state(s).adjudication.instant_counter_windows) == int(fault != 'after_commit')
    result = await react(client, s, headers, payload)
    assert result['damage'] == 0
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert ward.spell_slots['4th'] == 0 and ward.hp_current == 100 and combat.current_turn_index == 1


@pytest.mark.parametrize('after', [False, True])
async def test_initial_ai_payment_fault_preserves_original_intent(client, db_session, counter_battle, monkeypatch, after):
    import api.combat.ai_turn as endpoint
    s, combat, headers, ward, decision = counter_battle
    original_commit = endpoint.commit_revisioned
    async def fail(*args, **kwargs):
        if after: await original_commit(*args, **kwargs)
        raise RuntimeError('injected initial AI payment')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='injected'):
            await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    await db_session.rollback()
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 2 - int(after)
    await begin(client, counter_battle)
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert len(read_gameplay_state(s).adjudication.instant_counter_windows) == 1
    assert decision.await_count == (1 if after else 2)


@pytest.mark.parametrize('lost', ['slot', 'reaction', 'prepared', 'distance', 'hands'])
async def test_changed_counter_eligibility_allows_free_decline(client, db_session, counter_battle, lost):
    s, combat, headers, ward, _ = counter_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    await db_session.commit()
    first = await begin(client, counter_battle)
    for obj in (s, ward, combat): await db_session.refresh(obj)
    if lost == 'slot': ward.spell_slots = {'1st': 3}
    if lost == 'reaction': combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    if lost == 'prepared':
        from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
        ward.prepared_spells = []
        ward.class_resources = {**(ward.class_resources or {}), PREPARED_SPELLS_CONFIRMED: True}
    if lost == 'distance': combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 19, 'y': 11}}
    if lost == 'hands': ward.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    await db_session.commit()
    failed = await client.post(f'/game/combat/{s.id}/reaction', headers=headers,
        json=choice(ward, combat, first, spell_slot_level=4))
    assert failed.status_code == 409, failed.text
    updated = await prompt(client, s, ward, headers)
    assert updated['options'] == []
    result = await react(client, s, headers, choice(ward, combat, first, 'decline'))
    assert result['damage'] > 0
    await db_session.refresh(ward)
    if lost != 'slot': assert ward.spell_slots['4th'] == 1


@pytest.mark.parametrize('never', [False, True])
async def test_handoff_to_ai_finishes_pending_counter(client, db_session, counter_battle, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, combat, headers, ward, _ = counter_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    await db_session.commit()
    await begin(client, counter_battle)
    for obj in (s, ward, combat): await db_session.refresh(obj)
    if never: ward.class_resources = {**ward.class_resources, 'counterspell_policy': 'never'}
    set_character_control(s, ward, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert (ward.hp_current == 100) == (not never)
    assert ward.spell_slots['3rd'] == (2 if never else 1)
    assert combat.current_turn_index == 1


async def test_current_controller_owns_reaction_and_replay(client, db_session, counter_battle, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, combat, headers, ward, _ = counter_battle
    guest = User(id=str(uuid4()), username='ai-counter-controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=ward.id, role='host', last_seen_at=datetime.utcnow())
    visitor = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host, visitor])
    await db_session.commit()
    first = await begin(client, counter_battle)
    for obj in (s, ward, combat): await db_session.refresh(obj)
    set_character_control(s, ward, user_id=guest.id)
    host.character_id, visitor.character_id = None, ward.id
    await db_session.commit()
    payload = choice(ward, combat, first, spell_slot_level=4)
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    public = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert first['pending_reaction_id'] not in str(public) and 'counter_resolution' not in str(public)
    for _ in range(2):
        rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
        assert rejected.status_code == 403
        result = await react(client, s, guest_headers, payload)
        assert result['damage'] == 0


async def test_force_end_clears_paid_ai_counter_without_advancing(client, db_session, counter_battle):
    from services.long_casting_clock_service import leave_combat_clock
    s, combat, headers, ward, _ = counter_battle
    await begin(client, counter_battle)
    for obj in (s, ward, combat): await db_session.refresh(obj)
    await leave_combat_clock(db_session, s, combat)
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert combat.current_turn_index == 0 and ward.hp_current == 100
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1
    result = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert result.status_code == 200 and not result.json()['pending_save']


async def test_counter_decline_then_shield_updates_both_receipts(client, db_session, counter_battle):
    s, combat, headers, ward, decision = counter_battle
    first = await begin(client, counter_battle)
    counter = choice(ward, combat, first, 'decline')
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_defense']
    public = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert 'counter_resolution' not in str(public) and 'instant_counter_windows' not in str(public)
    shield = public['turn_states'][ward.id]['pending_attack_reaction']
    result = await react(client, s, headers, {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': shield['pending_reaction_id'], 'target_id': shield['attacker_id'],
        'reaction_type': 'shield'})
    assert result['damage'] == 0 and not result['pending_save']
    old = await react(client, s, headers, counter)
    assert not old.get('pending_save') and not old.get('pending_defense')
    final = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert final.status_code == 200 and not final.json()['pending_save']
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1 and combat.current_turn_index == 1
    assert decision.await_count == 1


async def test_third_human_counter_can_save_the_first_counter(client, db_session, counter_battle):
    from models import Character
    s, combat, headers, ward, _ = counter_battle
    ally = await db_session.get(Character, s.player_character_id)
    ally.char_class, ally.subclass, ally.level = 'Wizard', None, 7
    ally.derived = calc_derived('Wizard', 7, ally.ability_scores, None)
    ally.known_spells = ally.prepared_spells = ['Counterspell']
    ally.spell_slots = {'4th': 1}
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
        'known_spells': ['Magic Missile', 'Counterspell'], 'prepared_spells': ['Counterspell']}]}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
    await db_session.commit()
    first = await begin(client, counter_battle)
    payload = choice(ward, combat, first, spell_slot_level=4)
    waiting = await react(client, s, headers, payload)
    assert waiting['pending_save']
    next_prompt = await prompt(client, s, ally, headers)
    assert next_prompt['caster_id'] == 'target' and next_prompt['spell_level'] == 4
    final = await react(client, s, headers, choice(ally, combat, next_prompt, spell_slot_level=4))
    assert final['damage'] == 0
    for obj in (s, ward, ally): await db_session.refresh(obj)
    assert ward.spell_slots['4th'] == ally.spell_slots['4th'] == 0
    assert s.game_state['enemies'][0]['spell_slots'] == {'1st': 1, '3rd': 2, '4th': 0}
    old = await react(client, s, headers, payload)
    assert not old.get('pending_save') and old['damage'] == 0


async def test_attack_cantrip_counter_is_before_any_attack_roll(client, db_session, counter_battle, monkeypatch):
    from unittest.mock import AsyncMock
    import services.combat_ai_spell_service as service
    s, combat, headers, ward, decision = counter_battle
    decision.return_value['action_name'] = '火焰射线'
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0], 'known_spells': ['Fire Bolt']}]}
    await db_session.commit()
    monkeypatch.setattr(service, '_roll_ai_spell_attack', AsyncMock(side_effect=AssertionError('attack before counter')))
    first = await begin(client, counter_battle)
    result = await react(client, s, headers, choice(ward, combat, first))
    assert result['damage'] == 0
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 2


async def test_ray_cast_continues_without_repaying_after_decline(client, db_session, counter_battle, combat_server_dice):
    s, combat, headers, ward, decision = counter_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    decision.return_value['action_name'] = '灼热射线'
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
        'known_spells': ['Scorching Ray'], 'spell_slots': {'2nd': 2}}]}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[3])
    first = await begin(client, counter_battle)
    assert ward.hp_current == 100
    payload = choice(ward, combat, first, 'decline')
    result = await react(client, s, headers, payload)
    assert result['damage'] > 0 and len(result['dice_result']['dice']['rays']) == 3
    await db_session.refresh(s)
    await db_session.refresh(ward)
    assert s.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert ward.hp_current == 100 - result['damage']
    assert (await react(client, s, headers, payload))['damage'] == result['damage']


async def test_counter_decline_then_indomitable_keeps_ai_root(client, db_session, counter_battle, combat_server_dice):
    s, combat, headers, ward, decision = counter_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 13
    ward.known_spells = ['Counterspell']
    ward.class_resources = {'indomitable_remaining': 1}
    decision.return_value['action_name'] = '失明/耳聋'
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
        'known_spells': ['Blindness/Deafness'], 'spell_slots': {'2nd': 2}}]}
    await db_session.commit()
    combat_server_dice(d20=[2, 20], damage=[3])
    first = await begin(client, counter_battle)
    payload = choice(ward, combat, first, 'decline')
    result = await react(client, s, headers, payload)
    assert result['pending_save']
    public = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    pending = public['turn_states'][ward.id]['pending_indomitable']
    final = await react(client, s, headers, {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'indomitable'})
    assert not final['pending_save']
    old = await react(client, s, headers, payload)
    assert not old.get('pending_save')
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert 'blinded' not in ward.conditions and ward.class_resources['indomitable_remaining'] == 0
    assert s.game_state['enemies'][0]['spell_slots']['2nd'] == 1 and combat.current_turn_index == 1


async def test_ai_companion_cast_can_be_defended_by_current_human(client, db_session, counter_battle):
    from models import Character
    from services.character_control_service import set_character_control
    s, combat, headers, ward, decision = counter_battle
    actor = await db_session.get(Character, s.player_character_id)
    actor.char_class, actor.subclass, actor.level = 'Wizard', None, 7
    actor.derived = calc_derived('Wizard', 7, actor.ability_scores, None)
    actor.known_spells = actor.prepared_spells = ['Counterspell']
    actor.spell_slots = {'4th': 1}
    set_character_control(s, ward, user_id=None)
    ward.known_spells = ward.prepared_spells = ['Magic Missile']
    decision.return_value['target_id'] = 'target'
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
        'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}}]}
    combat.turn_order = [combat.turn_order[2], combat.turn_order[0], combat.turn_order[1]]
    await db_session.commit()
    command = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{ward.id}'}
    waiting = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    saved = await prompt(client, s, actor, headers)
    result = await react(client, s, headers, choice(actor, combat, saved, spell_slot_level=4))
    assert result['damage'] > 0
    for obj in (s, actor, ward): await db_session.refresh(obj)
    assert actor.spell_slots['4th'] == 0 and ward.spell_slots['1st'] == 2
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    old = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=command)
    assert old.status_code == 200 and old.json()['damage'] == result['damage'], old.text


async def test_removed_target_closes_window_without_effect_and_finishes_turn_once(client, db_session, counter_battle):
    s, combat, headers, ward, _ = counter_battle
    first = await begin(client, counter_battle)
    for obj in (s, combat, ward): await db_session.refresh(obj)
    ward.class_resources = {**ward.class_resources, 'world_presence': {'status': 'departed', 'reason': 'banishment'}}
    await db_session.commit()
    result = await react(client, s, headers, choice(ward, combat, first, 'decline'))
    assert result['damage'] == 0 and result['dice_result']['dice']['cancelled']
    for obj in (s, combat, ward): await db_session.refresh(obj)
    assert ward.hp_current == 100 and combat.current_turn_index == 1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1

    replay = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert replay.status_code == 200 and replay.json()['next_turn_index'] == 1


async def test_countered_ai_concentration_does_not_refund_material_or_restore_old_spell(
        client, db_session, counter_battle, internal_stoneskin):
    s, combat, headers, ward, decision = counter_battle
    decision.return_value.update(action_name='石皮', target_id='target', spell_level=4)
    enemy = deepcopy(s.game_state['enemies'][0])
    enemy.update(known_spells=['Stoneskin'], spell_slots={'4th': 2}, concentration='bless',
        equipment={'gear': [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}], 'gold': 123})
    s.game_state = {**s.game_state, 'enemies': [enemy]}
    await db_session.commit()
    first = await begin(client, counter_battle)
    await db_session.refresh(s)
    paid = s.game_state['enemies'][0]
    assert paid['equipment']['gear'][0]['quantity'] == 1 and paid['spell_slots']['4th'] == 1
    assert paid['concentration'] != 'bless'
    result = await react(client, s, headers, choice(ward, combat, first, spell_slot_level=4))
    assert result['damage'] == 0
    await db_session.refresh(s)
    ended = s.game_state['enemies'][0]
    assert not ended.get('concentration')
    assert ended['equipment']['gear'][0]['quantity'] == 1 and ended['equipment']['gold'] == 123
    assert ended['spell_slots']['4th'] == 1


async def test_evicted_ai_root_never_reexecutes_paid_spell(client, db_session, counter_battle):
    from services.gameplay_domain import write_gameplay_state
    from services.ai_counterspell_service import identity
    s, combat, headers, ward, _ = counter_battle
    first = await begin(client, counter_battle)
    await react(client, s, headers, choice(ward, combat, first))
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    state.adjudication.combat_commands[identity(combat.id, '1:0:target')].response = None
    write_gameplay_state(s, state)
    await db_session.commit()
    response = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers, json=root(combat))
    assert response.status_code == 409 and '过期' in response.text
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1


async def test_queued_second_action_survives_counter_and_keeps_full_turn_receipt(client, db_session, counter_battle):
    s, combat, headers, ward, decision = counter_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    combat.turn_states = {**combat.turn_states, 'target': {'additional_actions_remaining': 1}}
    await db_session.commit()
    first = await begin(client, counter_battle)
    first_choice = choice(ward, combat, first, 'decline')
    result = await react(client, s, headers, first_choice)
    assert result['damage'] > 0 and result['ai_turn_continues']
    first_damage = result['damage']
    second = await begin(client, counter_battle)
    assert second['pending_reaction_id'] != first['pending_reaction_id']
    final = await react(client, s, headers, choice(ward, combat, second, spell_slot_level=4))
    assert final['damage'] == first_damage
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == 100 - first_damage and ward.spell_slots['4th'] == 0
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 0
    assert combat.current_turn_index == 1 and combat.turn_states['target']['additional_actions_remaining'] == 0
    replay = await react(client, s, headers, first_choice)
    assert replay['damage'] == first_damage and not replay.get('pending_save')
    assert decision.await_count == 2
