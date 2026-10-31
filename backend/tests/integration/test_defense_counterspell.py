"""Real AI weapon hit -> paid defense -> nested counter -> original hit/turn."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


@pytest.fixture
async def defense_battle(db_session, incoming_battle):
    s, c, combat, headers, decision = incoming_battle
    c.known_spells = c.prepared_spells = ['Shield', 'Absorb Elements']
    c.concentration = None
    peer = Character(id=str(uuid4()), session_id=s.id, user_id=c.user_id, is_player=False,
        name='Counter defender', race='Human', char_class='Wizard', level=7, hp_current=30,
        ability_scores=deepcopy(c.ability_scores), derived=deepcopy(c.derived),
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1, '4th': 1},
        class_resources={}, conditions=[], condition_durations={})
    db_session.add(peer)
    from services.character_control_service import set_character_control
    set_character_control(s, peer, user_id=c.user_id)
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, char_class='Wizard', level=7, equipment={}, class_resources={})
    enemies[0]['derived']['damage_type'] = 'fire'
    s.game_state = {**s.game_state, 'enemies': enemies, 'companion_ids': [peer.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': peer.id, 'name': peer.name, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    return s, c, combat, headers, decision, peer


async def begin(client, battle, kind='shield'):
    s, c, combat, headers, decision, _ = battle
    first = await ai_turn(client, (s, c, combat, headers, decision))
    body = {'character_id': c.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'target_id': 'enemy'}
    response = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json(), body


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_defense_counter_preserves_cost_hit_and_ai_turn(client, db_session, defense_battle, kind, reply):
    s, c, combat, headers, decision, peer = defense_battle
    waiting, root = await begin(client, defense_battle, kind)
    assert waiting['pending_counterspell'] and waiting['pending_save']
    assert 'pending_defense_cast' not in str(waiting) and 'pending_snapshot' not in str(waiting)
    for obj in (s, c, combat): await db_session.refresh(obj)
    original = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    raw = original.pending_snapshot['events'][0]['damage']
    assert c.hp_current == 30 and c.spell_slots['1st'] == 2
    assert 'shield_spell' not in c.conditions and 'absorb_elements' not in str(c.class_resources)
    assert get_turn_state(combat, c.id)['reaction_used']
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    assert (await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=root)).json() == waiting
    saved = await prompt(client, s, peer, headers)
    payload = choice(peer, combat, saved, reply, spell_slot_level=4 if reply == 'counterspell' else None)
    a, b = await asyncio.gather(*(client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    done = a.json()
    assert not done['pending_counterspell']
    expected = raw if reply == 'decline' else 0 if kind == 'shield' else raw // 2
    assert done['reaction_effect']['incoming_attack']['damage'] == expected
    for obj in (s, c, combat, peer): await db_session.refresh(obj)
    assert c.hp_current == 30 - expected and c.spell_slots['1st'] == 2
    assert ('shield_spell' in c.conditions) == (kind == 'shield' and reply == 'counterspell')
    assert peer.spell_slots == {'3rd': 1, '4th': int(reply != 'counterspell')}
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    replay = await react(client, s, headers, root)
    assert not replay['pending_counterspell'] and replay['reaction_effect'] == done['reaction_effect']
    changed = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json={**root, 'reaction_type': 'decline'})
    assert changed.status_code == 409
    resumed = await ai_turn(client, (s, c, combat, headers, decision))
    assert not resumed.get('reaction_prompt')
    assert decision.await_count == 1
    for obj in (c, combat): await db_session.refresh(obj)
    assert c.hp_current == 30 - expected * 2
    assert combat.current_turn_index == 1
    assert not get_turn_state(combat, 'enemy').get('ai_attack_continuation')


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_counter_resolution_failure_retry(client, db_session, defense_battle, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s, c, combat, headers, _, peer = defense_battle
    _, root = await begin(client, defense_battle)
    payload = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    real_effect, real_commit = service.settle_incoming_hit, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real_effect(*args, **kwargs)
        raise RuntimeError('defense fault')
    async def fail_commit(self):
        if fault == 'after_commit': await real_commit(self)
        raise RuntimeError('defense fault')
    monkeypatch.setattr(service, 'settle_incoming_hit', fail_effect if fault == 'effect' else real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else real_commit)
    with pytest.raises(RuntimeError, match='defense fault'):
        await react(client, s, headers, payload)
    monkeypatch.setattr(service, 'settle_incoming_hit', real_effect)
    monkeypatch.setattr(AsyncSession, 'commit', real_commit)
    if fault != 'after_commit':
        for obj in (c, peer, s): await db_session.refresh(obj)
        assert c.hp_current == 30 and 'shield_spell' not in c.conditions
        assert peer.spell_slots['4th'] == 1 and read_gameplay_state(s).adjudication.instant_counter_windows
    done = await react(client, s, headers, payload)
    assert done['reaction_effect']['incoming_attack']['damage'] == 0
    await db_session.refresh(c)
    await db_session.refresh(peer)
    assert c.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0
    assert not (await react(client, s, headers, root))['pending_counterspell']


async def test_stale_window_preserves_new_trigger(client, db_session, defense_battle):
    s, c, combat, headers, _, peer = defense_battle
    _, root = await begin(client, defense_battle)
    saved = await prompt(client, s, peer, headers)
    await db_session.refresh(combat)
    state = get_turn_state(combat, c.id)
    state['pending_defense_cast'] = {'counterspell_id': 'new-cast'}
    state['pending_attack_reaction'] = {'trigger': 'incoming_attack', 'pending_reaction_id': 'new-hit'}
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    current = await prompt(client, s, peer, headers)
    assert not current['options']
    done = await react(client, s, headers, choice(peer, combat, saved, 'decline'))
    assert done['reaction_effect']['cancelled']
    for obj in (c, combat): await db_session.refresh(obj)
    assert c.hp_current == 30 and c.spell_slots['1st'] == 2 and 'shield_spell' not in c.conditions
    assert get_turn_state(combat, c.id)['pending_attack_reaction']['pending_reaction_id'] == 'new-hit'
    assert get_turn_state(combat, c.id)['pending_defense_cast']['counterspell_id'] == 'new-cast'


@pytest.mark.parametrize('after', [False, True])
async def test_initial_payment_commit_failure(client, db_session, defense_battle, monkeypatch, after):
    from api.combat import reactions
    s, c, combat, headers, decision, _ = defense_battle
    first = await ai_turn(client, (s, c, combat, headers, decision))
    body = {'character_id': c.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']}
    commit = reactions.commit_revisioned
    async def fail(*args, **kwargs):
        if after: await commit(*args, **kwargs)
        raise RuntimeError('payment fault')
    monkeypatch.setattr(reactions, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='payment fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(reactions, 'commit_revisioned', commit)
    if not after:
        for obj in (c, s, combat): await db_session.refresh(obj)
        assert c.spell_slots['1st'] == 3 and not get_turn_state(combat, c.id).get('reaction_used')
        assert not read_gameplay_state(s).adjudication.instant_counter_windows
    result = await react(client, s, headers, body)
    assert result['pending_counterspell']
    for obj in (c, s): await db_session.refresh(obj)
    assert c.spell_slots['1st'] == 2 and s.game_state['enemies'][0]['spell_slots']['3rd'] == 0


async def test_waiting_guards_private_state_and_paid_root_cannot_counter_itself(client, db_session, defense_battle, combat_turn_intent):
    s, c, combat, headers, _, peer = defense_battle
    c.known_spells = c.prepared_spells = [*c.known_spells, 'Counterspell']
    c.spell_slots = {**c.spell_slots, '3rd': 2}
    await db_session.commit()
    await begin(client, defense_battle)
    snapshot = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert 'pending_defense_cast' not in str(snapshot) and 'pending_snapshot' not in str(snapshot)
    assert not snapshot['turn_states'][c.id].get('pending_spell_reaction')
    assert snapshot['turn_states'][peer.id]['pending_spell_reaction']
    blocked = await client.post(f'/game/combat/{s.id}/ai-turn', headers=headers)
    assert blocked.status_code == 409, blocked.text
    await db_session.refresh(c)
    assert c.spell_slots['3rd'] == 2


@pytest.mark.parametrize('never', [False, True])
async def test_control_to_ai_resolves_existing_counter_once(client, db_session, defense_battle, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, c, combat, _, _, peer = defense_battle
    await begin(client, defense_battle)
    for obj in (s, c, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert ('shield_spell' in c.conditions) == (not never)
    assert peer.spell_slots['3rd'] == int(never)
    assert c.spell_slots['1st'] == 2


async def test_force_end_keeps_cost_without_applying_saved_hit(client, db_session, defense_battle):
    from services.long_casting_clock_service import leave_combat_clock
    s, c, combat, headers, _, peer = defense_battle
    _, root = await begin(client, defense_battle)
    for obj in (s, c, combat): await db_session.refresh(obj)
    await leave_combat_clock(db_session, s, combat)
    s.combat_active = False
    await db_session.commit()
    done = await react(client, s, headers, root)
    assert not done['pending_counterspell'] and done['reaction_effect']['cancelled'] and done['combat_over']
    await db_session.refresh(c)
    assert c.hp_current == 30 and c.spell_slots['1st'] == 2 and 'shield_spell' not in c.conditions
    assert not read_gameplay_state(s).adjudication.instant_counter_windows


async def test_multiplayer_current_controller_required_for_root_and_counter_replay(client, db_session, defense_battle, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, combat, headers, _, peer = defense_battle
    guest = User(id=str(uuid4()), username='defense-counter-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    seats = [SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())]
    db_session.add_all(seats)
    set_character_control(s, peer, user_id=sample_user.id)
    await db_session.commit()
    _, root = await begin(client, defense_battle)
    saved = await prompt(client, s, peer, headers)
    for obj in (s, c, combat, peer): await db_session.refresh(obj)
    set_character_control(s, peer, user_id=guest.id)
    set_character_control(s, c, user_id=guest.id)
    seats[0].character_id, seats[1].character_id = None, c.id
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    snapshot = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    assert saved['pending_reaction_id'] not in str(snapshot)
    assert 'pending_defense_cast' not in str(snapshot)
    payload = choice(peer, combat, saved, spell_slot_level=4)
    for request in (root, payload):
        denied = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=request)
        assert denied.status_code == 403, denied.text
    done = await react(client, s, guest_headers, payload)
    assert done['reaction_effect']['incoming_attack']['damage'] == 0
    assert not (await react(client, s, guest_headers, root))['pending_counterspell']
    denied = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=payload)
    assert denied.status_code == 403


async def test_old_trigger_without_identity_gets_stable_paid_receipt(client, db_session, defense_battle):
    s, c, combat, headers, decision, peer = defense_battle
    await ai_turn(client, (s, c, combat, headers, decision))
    await db_session.refresh(combat)
    state = get_turn_state(combat, c.id)
    state['pending_attack_reaction'] = deepcopy(state['pending_attack_reaction'])
    state['pending_attack_reaction'].pop('pending_reaction_id')
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    snapshot = (await client.get(f'/game/combat/{s.id}', headers=headers)).json()
    old = snapshot['turn_states'][c.id]['pending_attack_reaction']
    root = {'character_id': c.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': old['pending_reaction_id']}
    assert root['pending_reaction_id'].startswith('legacy-')
    waiting = await react(client, s, headers, root)
    assert waiting['pending_counterspell']
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    assert not (await react(client, s, headers, root))['pending_counterspell']
    await db_session.refresh(c)
    assert c.spell_slots['1st'] == 2


async def test_new_attack_does_not_receive_old_defense_or_saved_damage(client, db_session, defense_battle):
    s, c, combat, headers, _, peer = defense_battle
    await begin(client, defense_battle)
    saved = await prompt(client, s, peer, headers)
    await db_session.refresh(combat)
    state = get_turn_state(combat, c.id)
    state['pending_attack_reaction'] = {'trigger': 'incoming_attack', 'pending_reaction_id': 'replacement-hit'}
    save_turn_state(combat, c.id, state)
    await db_session.commit()
    assert not (await prompt(client, s, peer, headers))['options']
    done = await react(client, s, headers, choice(peer, combat, saved, 'decline'))
    assert done['reaction_effect']['cancelled']
    for obj in (c, combat): await db_session.refresh(obj)
    assert c.hp_current == 30 and 'shield_spell' not in c.conditions
    assert get_turn_state(combat, c.id)['pending_attack_reaction']['pending_reaction_id'] == 'replacement-hit'
    assert not get_turn_state(combat, c.id).get('pending_defense_cast')


async def test_counter_receipt_follows_later_concentration_choice(client, db_session, defense_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    s, c, combat, headers, _, peer = defense_battle
    c.char_class, c.level = 'Fighter', 9
    c.derived = {**calc_derived('Fighter', 9, c.ability_scores), 'ac': 14, 'hp_max': 30}
    c.class_resources = {'indomitable_remaining': 1}
    c.concentration = 'Bless'
    await db_session.commit()
    _, root = await begin(client, defense_battle)
    payload = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    combat_server_dice(d20=[1], damage=[4])
    damaged = await react(client, s, headers, payload)
    assert damaged['pending_save'] and damaged['reaction_prompt']['trigger'] == 'failed_saving_throw'
    await db_session.refresh(c)
    hp = c.hp_current
    save_prompt = damaged['reaction_prompt']
    answer = {'character_id': c.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': save_prompt['pending_reaction_id']}
    done = await react(client, s, headers, answer)
    assert not done['pending_save']
    for body in (root, payload):
        replay = await react(client, s, headers, body)
        assert not replay['pending_save'] and not replay['target_state']['concentration']
    await db_session.refresh(c)
    assert c.hp_current == hp and c.spell_slots['1st'] == 2 and c.class_resources['indomitable_remaining'] == 1
