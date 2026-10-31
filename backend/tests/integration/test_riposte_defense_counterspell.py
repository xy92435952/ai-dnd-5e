"""A missed active attack and its paid Riposte survive a defensive counter chain."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_active_miss_service import FRAME as MISS
from services.combat_riposte_protection_service import FRAME as RIPOSTE
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_active_riposte import riposte_battle, active_battle, protection_battle, incoming_battle, begin as begin_miss, choice as attack_choice  # noqa: F401
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_movement_incoming_reactions import choice as defense_choice

pytestmark = pytest.mark.integration


async def prepare_hit(client, db, fixture, dice, *, guarded=True, elemental=False):
    s, guard, combat, headers, reactor, ward, root = fixture
    ward.user_id = s.user_id
    ward.known_spells = ward.prepared_spells = ['Shield', 'Absorb Elements']
    ward.spell_slots = {'1st': 3}
    if elemental:
        reactor.equipment = {'weapons': [{'name': 'QA fire blade', 'equipped': True,
            'type': 'melee', 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    await db.commit()
    url, first, attack = await begin_miss(client, fixture, dice)
    for obj in (s, guard, combat, reactor, ward):
        await db.refresh(obj)
    if guarded:
        guard.fighting_style = 'Protection'
        guard.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
        combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 7, 'y': 6}}
    await db.commit()
    dice(d20=[10, 10], damage=[4, 3])
    waiting = await react(client, s, headers, attack)
    guard_body = None
    if guarded:
        view = (await client.get(url, headers=headers)).json()
        guard_body = attack_choice(guard, combat, view['turn_states'][guard.id]['pending_protection'])
        waiting = await react(client, s, headers, guard_body)
    peer = await arm_counters(db, s, combat, ward)
    incoming = deepcopy(combat.turn_states[ward.id]['pending_attack_reaction'])
    return attack, guard_body, peer, incoming, first


async def begin(client, db, fixture, dice, *, kind='shield', guarded=True):
    s, _, combat, headers, _, ward, _ = fixture
    attack, guard_body, peer, incoming, first = await prepare_hit(client, db, fixture, dice,
        guarded=guarded, elemental=kind == 'absorb_elements')
    defense = defense_choice(ward, combat, incoming, kind)
    waiting = await react(client, s, headers, defense)
    assert waiting['pending_counterspell'] and waiting['pending_save'] and waiting['pending_riposte'], waiting
    decline = choice(peer, combat, await prompt(client, s, peer, headers), 'decline')
    await react(client, s, headers, decline)
    return attack, guard_body, defense, decline, peer, incoming, first


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
@pytest.mark.parametrize('guarded', [False, True])
async def test_original_miss_and_riposte_keep_dice_costs_and_receipts(client, db_session, riposte_battle,
        combat_server_dice, kind, reply, guarded):
    s, _, combat, headers, reactor, ward, root = riposte_battle
    attack, guard_body, defense, decline, peer, incoming, first = await begin(
        client, db_session, riposte_battle, combat_server_dice, kind=kind, guarded=guarded)
    url = f'/game/combat/{s.id}'
    pending = await react(client, s, headers, attack)
    roll = deepcopy(pending['reaction_effect']['attack'])
    assert pending['pending_save'] and pending['pending_counterspell']
    for obj in (ward, reactor, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 2
    assert reactor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[reactor.id]['reaction_used']
    counter = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=counter) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    assert not a.json()['pending_save'] and not a.json()['pending_counterspell'] and not a.json()['pending_riposte']
    final = await react(client, s, headers, attack)
    assert final['reaction_effect']['attack'] == roll and final['dice_roll'] == pending['dice_roll']
    assert not final['reaction_effect']['awaiting_damage']
    raw = incoming['events'][0]['damage']
    damage = raw if reply == 'decline' else 0 if kind == 'shield' else raw // 2
    assert final['reaction_effect']['damage'] == damage
    for obj in (s, ward, reactor, combat, peer):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 - damage and ward.spell_slots['1st'] == 2
    assert reactor.class_resources['superiority_dice_remaining'] == 2
    assert peer.spell_slots['4th'] == int(reply != 'counterspell')
    assert MISS not in combat.turn_states[ward.id] and RIPOSTE not in combat.turn_states[reactor.id]
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    for request in (attack, guard_body, defense, decline, counter):
        if request:
            replay = await react(client, s, headers, request)
            assert not replay['pending_save'] and not replay['pending_counterspell'] and not replay['pending_riposte']
            assert not replay['reaction_prompt']
    original = (await client.post(url + '/attack-roll', headers=headers, json=root)).json()
    assert not original['hit'] and not original['pending_save'] and not original['pending_counterspell']
    assert original['dice_result']['attack'] == first['dice_result']['attack']
    assert original['turn_state']['attacks_made'] == 1


@pytest.mark.parametrize('stage', ['defense', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_both_attack_parents_commit_with_defense_and_counter(client, db_session, riposte_battle,
        combat_server_dice, monkeypatch, stage, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s, _, combat, headers, reactor, ward, root = riposte_battle
    if stage == 'defense':
        attack, guard_body, peer, incoming, _ = await prepare_hit(client, db_session, riposte_battle, combat_server_dice)
        defense = defense_choice(ward, combat, incoming, 'shield')
        request = defense
    else:
        attack, guard_body, defense, _, peer, _, _ = await begin(client, db_session, riposte_battle, combat_server_dice)
        request = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    method = 'pay_defense_spell' if stage == 'defense' else 'settle_incoming_hit'
    effect, commit = getattr(service, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await effect(*args, **kwargs)
        raise RuntimeError('Riposte defense fault')
    async def fail_commit(db):
        if fault == 'after_commit':
            await commit(db)
        raise RuntimeError('Riposte defense fault')
    monkeypatch.setattr(service, method, fail_effect if fault == 'effect' else effect)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    with pytest.raises(RuntimeError, match='Riposte defense fault'):
        await react(client, s, headers, request)
    monkeypatch.setattr(service, method, effect)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30
    assert ward.spell_slots['1st'] == (3 if stage == 'defense' and fault != 'after_commit' else 2)
    assert peer.spell_slots['4th'] == (0 if stage == 'counter' and fault == 'after_commit' else 1)
    done = await react(client, s, headers, request)
    if stage == 'defense':
        assert done['pending_counterspell']
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    assert not done['pending_save'] and not done['pending_counterspell']
    for obj in (ward, peer, reactor, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0
    assert reactor.class_resources['superiority_dice_remaining'] == 2
    assert MISS not in combat.turn_states[ward.id] and RIPOSTE not in combat.turn_states[reactor.id]
    for body in (attack, guard_body, defense):
        assert not (await react(client, s, headers, body))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/attack-roll', headers=headers, json=root)).json()['pending_save']


@pytest.mark.parametrize('never', [False, True])
async def test_ai_counter_takeover_finishes_both_original_attacks(client, db_session, riposte_battle,
        combat_server_dice, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, _, combat, headers, reactor, ward, root = riposte_battle
    attack, _, defense, _, peer, incoming, _ = await begin(client, db_session, riposte_battle, combat_server_dice)
    for obj in (s, combat, peer):
        await db_session.refresh(obj)
    if never:
        peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    for obj in (ward, peer, reactor, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 - (incoming['events'][0]['damage'] if never else 0)
    assert peer.spell_slots['4th'] == int(never)
    assert MISS not in combat.turn_states[ward.id] and RIPOSTE not in combat.turn_states[reactor.id]
    for request in (attack, defense):
        assert not (await react(client, s, headers, request))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/attack-roll', headers=headers, json=root)).json()['pending_save']


async def test_concentration_after_counter_keeps_all_receipts_current(client, db_session, riposte_battle, combat_server_dice):
    from tests.integration.test_ray_concentration import configure_ward
    s, _, combat, headers, reactor, ward, root = riposte_battle
    attack, guard_body, defense, decline, peer, incoming, _ = await begin(client, db_session,
        riposte_battle, combat_server_dice, kind='absorb_elements')
    await db_session.refresh(ward)
    await configure_ward(db_session, ward)
    combat_server_dice(d20=[1], damage=[6])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_save'] and not waiting['pending_counterspell']
    assert waiting['reaction_prompt']['trigger'] == 'failed_saving_throw'
    combat_server_dice(d20=[20], damage=[6])
    save = defense_choice(ward, combat, waiting['reaction_prompt'], 'indomitable')
    assert not (await react(client, s, headers, save))['pending_save']
    for body in (attack, guard_body, defense, decline, counter, save):
        replay = await react(client, s, headers, body)
        assert not replay['pending_save'] and not replay['pending_counterspell'] and not replay['reaction_prompt']
    for obj in (ward, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 - incoming['events'][0]['damage'] // 2 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 2 and ward.spell_slots['1st'] == 2
    assert MISS not in combat.turn_states[ward.id] and RIPOSTE not in combat.turn_states[reactor.id]
    assert not (await client.post(f'/game/combat/{s.id}/attack-roll', headers=headers, json=root)).json()['pending_save']


@pytest.mark.parametrize('change', ['miss', 'riposte', 'force_end'])
async def test_changed_parent_cannot_receive_old_defense(client, db_session, riposte_battle, combat_server_dice, change):
    s, _, combat, headers, reactor, ward, _ = riposte_battle
    _, _, defense, _, peer, _, _ = await begin(client, db_session, riposte_battle, combat_server_dice)
    pending = await prompt(client, s, peer, headers)
    for obj in (s, combat):
        await db_session.refresh(obj)
    if change == 'force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session, s, combat)
        s.combat_active = False
    else:
        states = deepcopy(combat.turn_states)
        if change == 'miss':
            states[ward.id][MISS]['origin']['key'] = 'attack:replacement'
        else:
            states[reactor.id][RIPOSTE]['maneuver']['die'] = '1d20'
        combat.turn_states = states
    await db_session.commit()
    if change != 'force_end':
        assert not (await prompt(client, s, peer, headers))['options']
        await react(client, s, headers, choice(peer, combat, pending, 'decline'))
    replay = await react(client, s, headers, defense)
    assert replay['reaction_effect']['cancelled'] and not replay['pending_counterspell']
    for obj in (s, ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    if change == 'miss':
        assert combat.turn_states[ward.id][MISS]['origin']['key'] == 'attack:replacement'
    if change == 'riposte':
        assert combat.turn_states[reactor.id][RIPOSTE]['maneuver']['die'] == '1d20'


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements', 'decline'])
async def test_no_counter_candidates_still_finish_both_parents(client, db_session, riposte_battle, combat_server_dice, kind):
    s, _, combat, headers, _, ward, root = riposte_battle
    attack, guard_body, peer, incoming, _ = await prepare_hit(client, db_session, riposte_battle,
        combat_server_dice, elemental=kind == 'absorb_elements')
    peer.known_spells = peer.prepared_spells = []
    enemies = deepcopy(s.game_state['enemies'])
    enemies[-1]['known_spells'] = []
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    defense = defense_choice(ward, combat, incoming, kind)
    done = await react(client, s, headers, defense)
    assert not done['pending_save'] and not done['pending_counterspell']
    final = await react(client, s, headers, attack)
    raw = incoming['events'][0]['damage']
    assert final['reaction_effect']['damage'] == (0 if kind == 'shield' else raw // 2 if kind == 'absorb_elements' else raw)
    for body in (guard_body, defense):
        assert not (await react(client, s, headers, body))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/attack-roll', headers=headers, json=root)).json()['pending_save']


@pytest.mark.parametrize('reroll', [False, True])
async def test_paid_weapon_dice_selection_survives_defensive_counter(client, db_session, riposte_battle,
        combat_server_dice, reroll):
    from services.dnd_rules import calc_derived
    s, _, combat, headers, reactor, ward, root = riposte_battle
    ward.user_id = s.user_id
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots = {'1st': 3}
    reactor.fighting_style = 'Great Weapon Fighting'
    reactor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    reactor.derived = {**calc_derived('Fighter', 10, reactor.ability_scores, reactor.subclass,
        fighting_style=reactor.fighting_style), 'hp_max': 30, 'ac': 14}
    await db_session.commit()
    _, _, attack = await begin_miss(client, riposte_battle, combat_server_dice)
    combat_server_dice(d20=[10], damage=[1, 2])
    waiting = await react(client, s, headers, attack)
    p = waiting['reaction_prompt']
    assert [die['value'] for die in p['dice']] == [1, 2]
    selected = {'character_id': reactor.id, 'combat_id': combat.id, 'target_id': ward.id,
        'pending_reaction_id': p['pending_reaction_id'], 'reaction_type': 'gwf_reroll' if reroll else 'decline'}
    if reroll:
        selected['gwf_dice'] = [0]
    combat_server_dice(d20=[1], damage=[6, 4])
    waiting = await react(client, s, headers, selected)
    rolls = deepcopy(waiting['weapon_dice_choice']['rolls'])
    assert rolls == ([6, 2] if reroll else [1, 2])
    peer = await arm_counters(db_session, s, combat, ward)
    defense = defense_choice(ward, combat, combat.turn_states[ward.id]['pending_attack_reaction'], 'shield')
    assert (await react(client, s, headers, defense))['pending_counterspell']
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    assert not (await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)))['pending_save']
    final = await react(client, s, headers, attack)
    assert final['reaction_effect']['damage'] == 0
    assert final['reaction_effect']['attack']['d20'] == 10
    assert final['reaction_effect']['damage_roll']['rolls'] == rolls
    for request in (selected, defense):
        assert not (await react(client, s, headers, request))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/attack-roll', headers=headers, json=root)).json()['pending_save']
    await db_session.refresh(reactor)
    assert reactor.class_resources['superiority_dice_remaining'] == 2


async def test_current_controller_owns_saved_hit_and_counter(client, db_session, riposte_battle,
        combat_server_dice, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, guard, combat, headers, _, ward, root = riposte_battle
    _, _, defense, _, peer, _, _ = await begin(client, db_session, riposte_battle, combat_server_dice)
    pending = await prompt(client, s, peer, headers)
    for obj in (s, combat, peer, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='riposte-counter-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=guard.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(s, ward, user_id=guest.id)
    set_character_control(s, peer, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    counter = choice(peer, combat, pending, spell_slot_level=4)
    url = f'/game/combat/{s.id}'
    assert pending['pending_reaction_id'] not in str((await client.get(url, headers=headers)).json())
    for request in (defense, counter):
        assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    assert not (await react(client, s, guest_headers, counter))['pending_save']
    for request in (defense, counter):
        assert not (await react(client, s, guest_headers, request))['pending_save']
        assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    assert (await client.post(url + '/attack-roll', headers=headers, json=root)).status_code == 403
    assert not (await client.post(url + '/attack-roll', headers=guest_headers, json=root)).json()['pending_save']


async def test_retaliation_concentration_returns_to_original_miss(client, db_session, riposte_battle, combat_server_dice):
    from tests.integration.test_ray_concentration import configure_ward
    s, _, combat, headers, reactor, ward, root = riposte_battle
    attack, guard_body, defense, _, peer, incoming, _ = await begin(client, db_session,
        riposte_battle, combat_server_dice, kind='absorb_elements')
    await db_session.refresh(ward)
    await db_session.refresh(reactor)
    ward.class_resources = {**ward.class_resources, 'temporary_hp': 20, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    await configure_ward(db_session, reactor)
    combat_server_dice(d20=[1], damage=[6])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_save'] and waiting['reaction_prompt']['reactor_character_id'] == reactor.id
    combat_server_dice(d20=[20], damage=[6])
    saved = defense_choice(reactor, combat, waiting['reaction_prompt'], 'indomitable')
    assert not (await react(client, s, headers, saved))['pending_save']
    for obj in (ward, reactor, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 and reactor.hp_current == 25
    assert ward.class_resources['temporary_hp'] == 20 - incoming['events'][0]['damage'] // 2
    assert reactor.concentration == 'Bless' and reactor.class_resources['indomitable_remaining'] == 2
    assert MISS not in combat.turn_states[ward.id] and RIPOSTE not in combat.turn_states[reactor.id]
    for request in (attack, guard_body, defense, counter, saved):
        assert not (await react(client, s, headers, request))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/attack-roll', headers=headers, json=root)).json()['pending_save']
