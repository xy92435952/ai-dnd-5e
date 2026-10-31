"""2014 Rebuke slot choices and interruption after ordinary incoming damage."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_reactions import reaction_battle  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_rebuke_counterspell import (  # noqa: F401
    after_battle, hit_battle, active_battle, protection_battle, prepare)

pytestmark = pytest.mark.integration


async def ordinary(db, battle, *, counters=False):
    s, hero, combat, headers, body = battle
    hero.known_spells, hero.prepared_spells = ['地狱烈焰'], []
    hero.equipment = {}
    hero.spell_slots = {'1st': 2, '3rd': 2, '4th': 2, '9th': 1}
    await db.commit()
    peer = await arm_counters(db, s, combat, hero) if counters else None
    return {**body, 'reaction_type': 'hellish_rebuke', 'spell_slot_level': 4}, peer


@pytest.mark.parametrize('level,count', [(None, 2), (1, 2), (3, 4), (9, 10)])
async def test_available_slots_cast_raw_dice_and_replay_exact_choice(client, db_session, reaction_battle, level, count):
    s, hero, combat, headers, _ = reaction_battle
    body, _ = await ordinary(db_session, reaction_battle)
    body.pop('spell_slot_level')
    if level is not None: body['spell_slot_level'] = level
    url = f'/game/combat/{s.id}'
    restored = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    options = [item for item in restored['options'] if item['type'] == 'hellish_rebuke']
    assert [item['spell_slot_level'] for item in options] == [1, 3, 4, 9]
    result = await react(client, s, headers, body)
    assert result['dice_roll']['count'] == count and result['dice_roll']['rolls'] == [4] * count
    assert result['reaction_effect']['slot_level'] == (level or 1)
    assert result['target_state']['hp_current'] == 100 - 4 * count
    await db_session.refresh(hero)
    assert hero.hp_current == 7 and hero.spell_slots[result['reaction_effect']['slot_used']] == (0 if level == 9 else 1)
    assert (await react(client, s, headers, body)) == result
    changed = await client.post(url + '/reaction', headers=headers, json={**body, 'spell_slot_level': 3 if level != 3 else 1})
    assert changed.status_code == 409


async def test_default_uses_lowest_remaining_slot_and_invalid_explicit_slot_never_pays(client, db_session, reaction_battle):
    s, hero, combat, headers, _ = reaction_battle
    body, _ = await ordinary(db_session, reaction_battle)
    hero.spell_slots = {'1st': 0, '3rd': 1}
    await db_session.commit()
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=body)
    assert rejected.status_code in {400, 409}
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots['3rd'] == 1 and not get_turn_state(combat, hero.id).get('reaction_used')
    body.pop('spell_slot_level')
    result = await react(client, s, headers, body)
    assert result['reaction_effect']['slot_used'] == '3rd' and result['dice_roll']['count'] == 4


@pytest.mark.parametrize('mode', ['silenced', 'gagged', 'hands', 'grapple', 'war_caster'])
async def test_rechecks_actual_components_before_payment_and_keeps_decline(client, db_session, reaction_battle, mode):
    s, hero, combat, headers, _ = reaction_battle
    body, _ = await ordinary(db_session, reaction_battle)
    if mode in {'silenced', 'gagged'}: hero.conditions = [mode]
    else:
        hero.equipment = {'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}
        if mode == 'war_caster': hero.feats = ['War Caster']
        if mode == 'grapple':
            hero.equipment = {'shield': {'name': 'Shield'}}
            s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
                'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': hero.id}}}]}
    await db_session.commit()
    url = f'/game/combat/{s.id}'
    pending = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack_reaction']
    result = await client.post(url + '/reaction', headers=headers, json=body)
    if mode == 'war_caster':
        assert result.status_code == 200 and result.json()['dice_roll']['count'] == 5
    else:
        assert not pending['options'] and result.status_code == 409, result.text
        await db_session.refresh(hero)
        assert hero.spell_slots['4th'] == 2
        body.pop('spell_slot_level')
        done = await react(client, s, headers, {**body, 'reaction_type': 'decline'})
        assert done['reaction_type'] == 'decline'
        await db_session.refresh(hero)
        assert hero.spell_slots['4th'] == 2


async def begin(client, db, battle):
    s, hero, combat, headers, _ = battle
    body, peer = await ordinary(db, battle, counters=True)
    started = await react(client, s, headers, body)
    assert started['pending_counterspell'] and started['dice_roll'] is None
    assert started['reaction_prompt']['spell_level'] == 4
    decline = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    await react(client, s, headers, decline)
    return body, peer, decline


@pytest.mark.parametrize('counter,enemy_roll,damage', [(True, 20, 20), (False, 20, 0), (False, 1, 20)])
async def test_enemy_counter_checks_actual_upcast_level_and_never_rolls_early(client, db_session,
        reaction_battle, combat_server_dice, monkeypatch, counter, enemy_roll, damage):
    from services import hellish_rebuke_service as rules
    s, hero, combat, headers, _ = reaction_battle
    rolls = Mock(wraps=rules.roll_dice)
    monkeypatch.setattr(rules, 'roll_dice', rolls)
    cast, peer, declined = await begin(client, db_session, reaction_battle)
    assert rolls.call_count == 0
    combat_server_dice(d20=[enemy_roll, 1], damage=[4])
    # A countered enemy never rolls its counter check; keep the target save low.
    if counter: combat_server_dice(d20=[1], damage=[4])
    answer = choice(peer, combat, await prompt(client, s, peer, headers),
        'counterspell' if counter else 'decline', spell_slot_level=4 if counter else None)
    url = f'/game/combat/{s.id}/reaction'
    results = await asyncio.gather(*(client.post(url, headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert not done['pending_counterspell'] and done['reaction_effect']['damage_dealt'] == damage
    assert rolls.call_count == (2 if damage else 0)
    for obj in (s, hero, peer, combat): await db_session.refresh(obj)
    assert s.game_state['enemies'][0]['hp_current'] == 100 - damage
    assert hero.hp_current == 7 and hero.spell_slots['4th'] == 1
    assert s.game_state['enemies'][1]['spell_slots']['3rd'] == 1
    assert peer.spell_slots['4th'] == int(not counter)
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    for body in (cast, declined, answer):
        saved = await react(client, s, headers, body)
        assert not saved['pending_counterspell'] and saved['reaction_effect']['damage_dealt'] == damage


@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_failures_around_payment_enemy_damage_and_commit_recover_once(client, db_session,
        reaction_battle, combat_server_dice, monkeypatch, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as service
    s, hero, combat, headers, _ = reaction_battle
    if phase == 'cast': body, peer = await ordinary(db_session, reaction_battle, counters=True)
    else:
        _, peer, _ = await begin(client, db_session, reaction_battle)
        body = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_paid_enemy_rebuke'
    real_effect, real_commit = getattr(service, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_effect(*args, **kwargs)
        raise RuntimeError('rebuke fault')
    async def fail_commit(self):
        if fault == 'after_commit': await real_commit(self)
        raise RuntimeError('rebuke fault')
    monkeypatch.setattr(service, method, fail_effect if fault == 'effect' else real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else real_commit)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='rebuke fault'): await react(client, s, headers, body)
    monkeypatch.setattr(service, method, real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', real_commit)
    for obj in (s, hero, combat, peer): await db_session.refresh(obj)
    assert hero.spell_slots['4th'] == (2 if phase == 'cast' and fault != 'after_commit' else 1)
    assert s.game_state['enemies'][0]['hp_current'] == (80 if phase == 'counter' and fault == 'after_commit' else 100)
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert done['reaction_effect']['damage_dealt'] == 20


@pytest.mark.parametrize('change', ['target_gone', 'target_banished', 'marker', 'new_incoming', 'end'])
async def test_cancel_only_own_window_without_new_damage(client, db_session, reaction_battle,
        monkeypatch, change):
    from services import hellish_rebuke_service as rules
    from services.long_casting_clock_service import leave_combat_clock
    s, hero, combat, headers, _ = reaction_battle
    cast, peer, _ = await begin(client, db_session, reaction_battle)
    pending = await prompt(client, s, peer, headers)
    for obj in (s, hero, combat): await db_session.refresh(obj)
    if change == 'target_gone': s.game_state = {**s.game_state, 'enemies': s.game_state['enemies'][1:]}
    elif change == 'target_banished':
        s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
            'class_resources': {'world_presence': {'status': 'departed', 'reason': 'banishment'}}}, *s.game_state['enemies'][1:]]}
    elif change in {'marker', 'new_incoming'}:
        state = get_turn_state(combat, hero.id)
        if change == 'marker': state['pending_defense_cast'] = {'counterspell_id': 'replacement'}
        else: state['pending_attack_reaction'] = {'pending_reaction_id': 'replacement'}
        save_turn_state(combat, hero.id, state)
    else: await leave_combat_clock(db_session, s, combat)
    await db_session.commit()
    monkeypatch.setattr(rules, 'roll_dice', Mock(side_effect=AssertionError('cancelled cast rolled damage')))
    if change != 'end':
        done = await react(client, s, headers, choice(peer, combat, pending, 'decline'))
        assert done['reaction_effect']['cancelled']
    for obj in (s, hero, combat): await db_session.refresh(obj)
    assert hero.spell_slots['4th'] == 1 and not read_gameplay_state(s).adjudication.instant_counter_windows
    if change == 'marker': assert get_turn_state(combat, hero.id)['pending_defense_cast']['counterspell_id'] == 'replacement'
    if change == 'new_incoming': assert get_turn_state(combat, hero.id)['pending_attack_reaction']['pending_reaction_id'] == 'replacement'


async def test_enemy_temp_hp_resistance_and_concentration_use_shared_injury(client, db_session,
        reaction_battle, combat_server_dice):
    s, hero, _, headers, _ = reaction_battle
    body, _ = await ordinary(db_session, reaction_battle)
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0],
        'resistances': ['fire'], 'class_resources': {'temporary_hp': 3}, 'concentration': 'Bless'}]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    result = await react(client, s, headers, body)
    assert result['reaction_effect']['damage_dealt'] == 10
    assert result['target_state']['hp_current'] == 93 and result['target_state']['temporary_hp'] == 0
    await db_session.refresh(s)
    assert not s.game_state['enemies'][0]['concentration']


async def test_active_character_upcast_retains_paid_slot_through_counter_and_save(client, db_session,
        after_battle, combat_server_dice):
    s, _, combat, headers, ward, actor, _ = after_battle
    ward.spell_slots = {'4th': 1}
    await db_session.commit()
    _, _, _, cast, peer = await prepare(client, db_session, after_battle, combat_server_dice)
    cast['spell_slot_level'] = 4
    started = await react(client, s, headers, cast)
    assert started['reaction_prompt']['spell_level'] == 4
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    await db_session.refresh(ward)
    ward.conditions, ward.known_spells, ward.prepared_spells = ['gagged'], [], []
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert done['dice_roll']['count'] == 5 and done['reaction_effect']['damage_dealt'] == 20
    assert (await react(client, s, headers, cast))['reaction_effect']['slot_level'] == 4


async def test_real_ai_incoming_damage_enters_enemy_rebuke_window(client, db_session, incoming_battle,
        combat_server_dice):
    s, hero, combat, headers, decision = incoming_battle
    hero.known_spells, hero.concentration, hero.equipment = ['地狱烈焰'], None, {}
    hero.spell_slots = {'4th': 1}
    await db_session.commit()
    peer = await arm_counters(db_session, s, combat, hero)
    combat_server_dice(d20=[12], damage=[4])
    first = await ai_turn(client, incoming_battle)
    assert first['reaction_prompt']['resolution_stage'] == 'after_damage'
    cast = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'hellish_rebuke',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'spell_slot_level': 4}
    started = await react(client, s, headers, cast)
    assert started['pending_counterspell']
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert done['reaction_effect']['damage_dealt'] == 20
    assert decision.await_count == 1
    combat_server_dice(d20=[12], damage=[4])
    await ai_turn(client, incoming_battle)
    for obj in (hero, combat): await db_session.refresh(obj)
    assert hero.hp_current == 22 and combat.current_turn_index == 1
    assert decision.await_count == 1


async def test_enemy_target_can_counter_and_keeps_cost_when_its_check_fails(client, db_session,
        reaction_battle, combat_server_dice):
    s, hero, combat, headers, _ = reaction_battle
    body, _ = await ordinary(db_session, reaction_battle)
    s.game_state = {**s.game_state, 'enemies': [{**s.game_state['enemies'][0], 'known_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}, 'char_class': 'Wizard', 'equipment': {}}]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'enemy', 'is_enemy': True}]
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, body)
    assert done['reaction_effect']['damage_dealt'] == 20 and not done['pending_save']
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 0


@pytest.mark.parametrize('never', [False, True])
async def test_saved_enemy_cast_survives_ai_counter_control_handoff(client, db_session,
        reaction_battle, combat_server_dice, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, hero, combat, headers, _ = reaction_battle
    cast, peer, _ = await begin(client, db_session, reaction_battle)
    for obj in (s, hero, combat, peer): await db_session.refresh(obj)
    peer.class_resources = {'counterspell_policy': 'never'} if never else {}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20, 1], damage=[4])
    if not never: combat_server_dice(d20=[1], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert s.game_state['enemies'][0]['hp_current'] == (100 if never else 80)
    assert peer.spell_slots['4th'] == int(never)
    assert not (await react(client, s, headers, cast))['pending_counterspell']


async def test_multiplayer_new_controller_owns_saved_cast_and_counter(client, db_session,
        reaction_battle, sample_user, combat_server_dice):
    from datetime import datetime
    from uuid import uuid4
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    s, hero, combat, headers, _ = reaction_battle
    cast, peer, _ = await begin(client, db_session, reaction_battle)
    user = User(id=str(uuid4()), username='incoming-rebuke-guest', password_hash='unused')
    db_session.add(user)
    await db_session.flush()
    for obj in (s, hero, peer): await db_session.refresh(obj)
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=user.id, character_id=hero.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(s, hero, user_id=user.id)
    set_character_control(s, peer, user_id=user.id)
    await db_session.commit()
    guest = {'Authorization': f'Bearer {create_token(user.id, user.username)}'}
    url = f'/game/combat/{s.id}'
    assert (await client.post(url + '/reaction', headers=headers, json=cast)).status_code == 403
    assert not (await client.get(url, headers=headers)).json()['turn_states'][peer.id].get('pending_spell_reaction')
    answer = choice(peer, combat, await prompt(client, s, peer, guest), spell_slot_level=4)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, guest, answer)
    assert done['reaction_effect']['damage_dealt'] == 20
    assert not (await react(client, s, guest, cast))['pending_save']
