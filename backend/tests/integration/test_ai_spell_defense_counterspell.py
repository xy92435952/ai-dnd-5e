"""AI intent -> saved hit -> defense -> nested counter -> original AI turn."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice as defense_choice  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


@pytest.fixture
async def ai_defense_battle(db_session, ai_shield_battle, shield_battle):
    from services.dnd_rules import calc_derived
    s, combat, headers, ward, decision = ai_shield_battle
    peer = shield_battle[1]
    peer.char_class, peer.subclass, peer.level = 'Wizard', None, 7
    peer.derived = calc_derived('Wizard', 7, peer.ability_scores)
    peer.known_spells = peer.prepared_spells = []
    peer.spell_slots = {'3rd': 1, '4th': 1}
    set_character_control(s, ward, user_id=peer.user_id)
    ward.known_spells = ward.prepared_spells = ['Shield', 'Absorb Elements']
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(char_class='Wizard', level=7, equipment={'gear': ['Component Pouch']},
        known_spells=['Fire Bolt', 'Magic Missile', 'Scorching Ray', 'Counterspell'],
        spell_slots={'1st': 2, '2nd': 2, '3rd': 2}, class_resources={})
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    return s, combat, headers, ward, decision, peer


async def begin(client, db, battle, *, kind='shield', spell='bolt'):
    s, combat, headers, ward, decision, peer = battle
    decision.return_value.update(action_name={'bolt': '火焰射线', 'missile': '魔法飞弹', 'rays': '灼热射线'}[spell],
        spell_level={'bolt': 0, 'missile': 1, 'rays': 2}[spell])
    if kind == 'absorb_elements':
        ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    await db.commit()
    url = f'/game/combat/{s.id}'
    ai_request = {'combat_id': combat.id, 'expected_turn_token': '1:0:target'}
    pending = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert pending.status_code == 200 and pending.json()['pending_defense'], pending.text
    p = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    # Enable only the human counter after the AI's initial cast, so this suite
    # exercises the defensive child's window even without a root counter receipt.
    await db.refresh(peer)
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    await db.commit()
    defense = defense_choice(ward, combat, p, kind)
    waiting = await react(client, s, headers, defense)
    return url, ai_request, defense, waiting


@pytest.mark.parametrize('kind,spell', [('shield', 'bolt'), ('shield', 'missile'), ('shield', 'rays'), ('absorb_elements', 'rays')])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_original_ai_hit_cost_dice_and_turn_resume_once(client, db_session, ai_defense_battle,
        combat_server_dice, kind, spell, reply):
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    url, ai_request, defense, waiting = await begin(client, db_session, ai_defense_battle, kind=kind, spell=spell)
    assert waiting['pending_counterspell'] and waiting['pending_save']
    for obj in (s, ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2
    assert 'shield_spell' not in ward.conditions and 'absorb_elements' not in ward.class_resources
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    saved = deepcopy(get_turn_state(combat, 'target')['ai_spell_continuation'])
    original = saved['hit_resolution'].get('attack_roll')
    assert decision.await_count == 1 and combat.current_turn_index == 0
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'parent_pending' not in str(snapshot) and 'pending_defense_cast' not in str(snapshot)
    retry_ai = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert retry_ai.status_code == 200 and retry_ai.json()['pending_counterspell'], retry_ai.text
    assert get_turn_state(combat, 'target')['ai_spell_continuation'] == saved
    counter = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=counter) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    done = a.json()
    raw = 12 if spell == 'missile' else 18 if spell == 'rays' else 6
    expected = raw if reply == 'decline' else 0 if kind == 'shield' else raw // 2
    assert done['damage'] == expected and not done.get('pending_save')
    assert done['reaction_effect']['counterspelled'] == (reply == 'decline')
    for obj in (s, ward, combat, peer): await db_session.refresh(obj)
    assert ward.hp_current == 100 - expected and ward.spell_slots['1st'] == 2
    assert peer.spell_slots == {'3rd': 1, '4th': int(reply != 'counterspell')}
    assert s.game_state['enemies'][0]['spell_slots'] == {
        '1st': 1 if spell == 'missile' else 2, '2nd': 1 if spell == 'rays' else 2, '3rd': 1}
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert combat.current_turn_index == 1 and not get_turn_state(combat, 'target').get('ai_spell_continuation')
    if original and spell == 'bolt': assert done['attack_result']['d20'] == original['d20']
    for request in (defense, counter):
        replay = await react(client, s, headers, request)
        assert replay['damage'] == expected and not replay.get('pending_save')
        assert 'ai_counter_complete' not in replay
    replay_ai = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert replay_ai.status_code == 200 and replay_ai.json()['damage'] == expected, replay_ai.text
    assert decision.await_count == 1


async def test_later_concentration_choice_updates_entire_ai_receipt_chain(client, db_session,
        ai_defense_battle, combat_server_dice):
    from tests.integration.test_ray_concentration import configure_ward, save_prompt, save_choice
    s, combat, headers, ward, decision, peer = ai_defense_battle
    await configure_ward(db_session, ward)
    combat_server_dice(d20=[15, 1], damage=[3])
    url, root, defense, _ = await begin(client, db_session, ai_defense_battle,
        kind='absorb_elements', spell='rays')
    counter = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_concentration'] and waiting['pending_save']
    await db_session.refresh(ward)
    assert ward.hp_current == 97 and ward.concentration == 'Bless'
    root_wait = await client.post(url + '/ai-turn', headers=headers, json=root)
    assert root_wait.status_code == 200 and root_wait.json()['pending_concentration']
    assert not root_wait.json().get('pending_counterspell')
    p = await save_prompt(client, url, headers, ward)
    combat_server_dice(d20=[20, 15, 20, 15, 20], damage=[3])
    done = await react(client, s, headers, save_choice(ward, combat, p))
    assert not done.get('pending_save') and done['damage'] == 9
    for request in (defense, counter):
        replay = await react(client, s, headers, request)
        assert not replay.get('pending_save') and replay['damage'] == 9
        assert replay['target_results'] == done['target_results']
    final = await client.post(url + '/ai-turn', headers=headers, json=root)
    assert final.status_code == 200 and not final.json().get('pending_save')
    assert final.json()['target_results'] == done['target_results']
    for obj in (s, ward, combat, peer): await db_session.refresh(obj)
    assert ward.hp_current == 91 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 2
    assert ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0
    assert s.game_state['enemies'][0]['spell_slots']['2nd'] == 1 and combat.current_turn_index == 1
    assert decision.await_count == 1


async def test_current_controller_checked_before_nested_and_defense_replay(client, db_session,
        ai_defense_battle, combat_server_dice, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    s, combat, headers, ward, decision, peer = ai_defense_battle
    guest = User(id=str(uuid4()), username='ai-defense-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=peer.id,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url, _, defense, _ = await begin(client, db_session, ai_defense_battle)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    set_character_control(s, ward, user_id=guest.id)
    set_character_control(s, peer, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert p['pending_reaction_id'] not in str((await client.get(url, headers=headers)).json())
    counter = choice(peer, combat, p, spell_slot_level=4)
    for request in (defense, counter):
        denied = await client.post(url + '/reaction', headers=headers, json=request)
        assert denied.status_code == 403, denied.text
    assert (await react(client, s, guest_headers, counter))['damage'] == 0
    for request in (defense, counter):
        assert (await react(client, s, guest_headers, request))['damage'] == 0
        assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    assert decision.await_count == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_initial_defense_payment_is_atomic_and_replayable(client, db_session,
        ai_defense_battle, combat_server_dice, monkeypatch, after_commit):
    from sqlalchemy.ext.asyncio import AsyncSession
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{s.id}'
    pending = await client.post(url + '/ai-turn', headers=headers,
        json={'combat_id': combat.id, 'expected_turn_token': '1:0:target'})
    assert pending.status_code == 200 and pending.json()['pending_defense']
    p = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    await db_session.refresh(peer)
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    await db_session.commit()
    defense = defense_choice(ward, combat, p)
    commit = AsyncSession.commit
    async def failure(db):
        if after_commit: await commit(db)
        raise RuntimeError('initial defense payment fault')
    monkeypatch.setattr(AsyncSession, 'commit', failure)
    with pytest.raises(RuntimeError, match='initial defense payment fault'):
        await react(client, s, headers, defense)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, combat, ward): await db_session.refresh(obj)
    assert ward.spell_slots['1st'] == (2 if after_commit else 3)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == (1 if after_commit else 2)
    assert ward.hp_current == 100 and combat.current_turn_index == 0
    result = await react(client, s, headers, defense)
    assert result['pending_counterspell']
    for obj in (s, ward): await db_session.refresh(obj)
    assert ward.spell_slots['1st'] == 2 and s.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    assert decision.await_count == 1


async def test_incapacitated_defender_does_not_cancel_original_ai_damage(client, db_session,
        ai_defense_battle, combat_server_dice):
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, ai_defense_battle)
    p = await prompt(client, s, peer, headers)
    await db_session.refresh(ward)
    ward.conditions = ['incapacitated']
    await db_session.commit()
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert done['reaction_effect']['cancelled'] and not done['reaction_effect']['counterspelled']
    assert done['damage'] == 6 and not done.get('pending_save')
    assert (await react(client, s, headers, defense))['reaction_effect']['cancelled']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 94 and ward.spell_slots['1st'] == 2 and 'shield_spell' not in ward.conditions
    assert combat.current_turn_index == 1 and decision.await_count == 1


async def test_original_counter_decline_follows_later_defensive_counter(client, db_session,
        ai_defense_battle, combat_server_dice):
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    decision.return_value.update(action_name='魔法飞弹', spell_level=1)
    await db_session.commit()
    url = f'/game/combat/{s.id}'
    root = {'combat_id': combat.id, 'expected_turn_token': '1:0:target'}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=root)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'], waiting.text
    original_counter = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    first = await react(client, s, headers, original_counter)
    assert first['pending_defense']
    p = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    defense = defense_choice(ward, combat, p)
    assert (await react(client, s, headers, defense))['pending_counterspell']
    assert (await react(client, s, headers, original_counter))['pending_counterspell']
    done = await react(client, s, headers,
        choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert done['damage'] == 0 and not done.get('pending_save')
    for request in (original_counter, defense):
        replay = await react(client, s, headers, request)
        assert replay['damage'] == 0 and not replay.get('pending_save')
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    assert s.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0
    assert combat.current_turn_index == 1 and decision.await_count == 1


async def test_second_defender_updates_ai_root_and_first_nested_receipt(client, db_session,
        ai_defense_battle, combat_server_dice):
    s, combat, headers, ward, decision, peer = ai_defense_battle
    peer.hp_current, peer.derived = 100, {**peer.derived, 'hp_max': 100, 'ac': 15}
    peer.spell_slots = {**peer.spell_slots, '1st': 2}
    decision.return_value['_ray_targets'] = [ward.id, peer.id, ward.id]
    combat_server_dice(d20=[10], damage=[3])
    url, root, defense, _ = await begin(client, db_session, ai_defense_battle, spell='rays')
    await db_session.refresh(peer)
    peer.known_spells = peer.prepared_spells = ['Counterspell', 'Shield']
    await db_session.commit()
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_defense'] and not waiting.get('pending_counterspell')
    root_wait = await client.post(url + '/ai-turn', headers=headers, json=root)
    assert root_wait.status_code == 200 and root_wait.json()['pending_defense']
    p = (await client.get(url, headers=headers)).json()['turn_states'][peer.id]['pending_attack_reaction']
    done = await react(client, s, headers, defense_choice(peer, combat, p))
    assert done['damage'] == 12 and not done.get('pending_save')
    for request in (defense, counter):
        replay = await react(client, s, headers, request)
        assert not replay.get('pending_save') and replay['target_results'] == done['target_results']
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 88 and peer.hp_current == 100
    assert ward.spell_slots['1st'] == 2 and peer.spell_slots['1st'] == 1
    assert s.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert combat.current_turn_index == 1 and decision.await_count == 1


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_atomic_counter_failure_retry(client, db_session, ai_defense_battle,
        combat_server_dice, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import combat_ai_spell_hit_service as leaf
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    url, root, defense, _ = await begin(client, db_session, ai_defense_battle, spell='missile')
    request = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    real, commit = leaf.resolve_ai_spell_hit, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError('AI defense fault')
    async def fail_commit(db):
        if fault == 'after_commit': await commit(db)
        raise RuntimeError('AI defense fault')
    monkeypatch.setattr(leaf, 'resolve_ai_spell_hit', fail_effect if fault == 'effect' else real)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    with pytest.raises(RuntimeError, match='AI defense fault'):
        await react(client, s, headers, request)
    monkeypatch.setattr(leaf, 'resolve_ai_spell_hit', real)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    if fault != 'after_commit':
        for obj in (s, ward, combat, peer): await db_session.refresh(obj)
        assert ward.hp_current == 100 and 'shield_spell' not in ward.conditions
        assert peer.spell_slots['4th'] == 1 and combat.current_turn_index == 0
        assert read_gameplay_state(s).adjudication.instant_counter_windows
    done = await react(client, s, headers, request)
    assert done['damage'] == 0 and not done.get('pending_save')
    for obj in (ward, peer, combat): await db_session.refresh(obj)
    assert ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0 and combat.current_turn_index == 1
    assert (await react(client, s, headers, defense))['damage'] == 0
    assert (await client.post(url + '/ai-turn', headers=headers, json=root)).status_code == 200
    assert decision.await_count == 1


@pytest.mark.parametrize('change', ['parent', 'trigger', 'force_end'])
async def test_invalid_ai_parent_is_not_resumed(client, db_session, ai_defense_battle,
        combat_server_dice, change):
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, ai_defense_battle)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat): await db_session.refresh(obj)
    if change == 'force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session, s, combat)
        s.combat_active = False
    elif change == 'parent':
        state = get_turn_state(combat, 'target')
        state['ai_spell_continuation'] = {**state['ai_spell_continuation'], 'replacement': True}
        save_turn_state(combat, 'target', state)
    else:
        state = get_turn_state(combat, ward.id)
        state['pending_attack_reaction'] = {'trigger': 'incoming_attack', 'pending_reaction_id': 'new-hit'}
        save_turn_state(combat, ward.id, state)
    await db_session.commit()
    if change != 'force_end':
        assert not (await prompt(client, s, peer, headers))['options']
        await react(client, s, headers, choice(peer, combat, p, 'decline'))
    result = await react(client, s, headers, defense)
    assert result['reaction_effect']['cancelled'] and not result.get('pending_save')
    for obj in (ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2 and combat.current_turn_index == 0
    if change == 'parent': assert get_turn_state(combat, 'target')['ai_spell_continuation']['replacement']
    if change == 'trigger': assert get_turn_state(combat, ward.id)['pending_attack_reaction']['pending_reaction_id'] == 'new-hit'
    assert decision.await_count == 1


@pytest.mark.parametrize('never', [False, True])
async def test_counter_control_to_ai_uses_saved_decision(client, db_session, ai_defense_battle,
        combat_server_dice, never):
    from services.character_control_service import reconcile_control_change
    s, combat, headers, ward, decision, peer = ai_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, ai_defense_battle)
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert ward.hp_current == (94 if never else 100) and combat.current_turn_index == 1
    assert peer.spell_slots['3rd'] == int(never) and ward.spell_slots['1st'] == 2
    assert not (await react(client, s, headers, defense)).get('pending_save')
    assert decision.await_count == 1
