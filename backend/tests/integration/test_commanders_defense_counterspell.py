"""A commanded hit keeps its paid attack, dice and receipts across counters."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_commanders_service import FRAME
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_commanders_protection import prepare, choice as guard_choice
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_movement_incoming_reactions import choice as defense_choice
from tests.integration.test_ai_commanders import setup_command, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare_hit(client, db, fixture, dice, *, guarded=True, elemental=False, ranged=False):
    s, commander, ally, combat, _, host, guest = fixture
    url, root, attack, _, guard, ward = await prepare(client, db, fixture, mode='shield', ranged=ranged)
    for obj in (s, commander, ally, combat):
        await db.refresh(obj)
    commander.equipment = {}
    commander.known_spells = commander.prepared_spells = ['Shield', 'Absorb Elements']
    commander.spell_slots = {'1st': 3}
    if not guarded:
        guard.equipment = {}
    if elemental:
        ally.equipment = {'weapons': [{'name': 'QA fire blade', 'equipped': True,
            'type': 'ranged' if ranged else 'melee', 'damage': '1d8', 'damage_type': 'fire', 'magical': True,
            **({'ammo': 3, 'properties': ['ammunition'], 'range': {'normal': 150, 'long': 600}} if ranged else {})}]}
    await db.commit()
    dice(d20=[10, 10], damage=[4, 3, 6])
    first = await client.post(url + '/reaction', headers=guest, json=attack)
    assert first.status_code == 200, first.text
    guard_body = None
    if guarded:
        view = (await client.get(url, headers=host)).json()
        guard_body = guard_choice(guard, combat, view['turn_states'][guard.id]['pending_protection'])
        await react(client, s, host, guard_body)
    peer = await arm_counters(db, s, combat, commander)
    incoming = deepcopy(combat.turn_states[ward.id]['pending_attack_reaction'])
    return root, attack, guard_body, peer, incoming


async def begin(client, db, fixture, dice, *, kind='shield', guarded=True, ranged=False):
    s, ward, _, combat, _, host, _ = fixture
    root, attack, guard_body, peer, incoming = await prepare_hit(client, db, fixture, dice,
        guarded=guarded, elemental=kind == 'absorb_elements', ranged=ranged)
    defense = defense_choice(ward, combat, incoming, kind)
    waiting = await react(client, s, host, defense)
    assert waiting['pending_counterspell'] and waiting['pending_save'], waiting
    decline = choice(peer, combat, await prompt(client, s, peer, host), 'decline')
    await react(client, s, host, decline)
    return root, attack, guard_body, defense, decline, peer, incoming


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
@pytest.mark.parametrize('guarded', [False, True])
@pytest.mark.parametrize('ranged', [False, True])
async def test_commanded_defense_retains_costs_dice_and_receipts(client, db_session, cross_ready,
        combat_server_dice, kind, reply, guarded, ranged):
    s, commander, ally, combat, _, host, guest = cross_ready
    root, attack, guard_body, defense, decline, peer, incoming = await begin(
        client, db_session, cross_ready, combat_server_dice, kind=kind, guarded=guarded, ranged=ranged)
    url = f'/game/combat/{s.id}'
    pending = (await client.post(url + '/reaction', headers=guest, json=attack)).json()
    roll = deepcopy(pending['reaction_effect']['attack'])
    assert pending['pending_save'] and pending['pending_counterspell']
    for obj in (commander, ally, combat):
        await db_session.refresh(obj)
    assert commander.hp_current == 30 and commander.spell_slots['1st'] == 2
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[commander.id]['attacks_forgone'] == 1
    assert combat.turn_states[ally.id]['reaction_used'] and combat.turn_states[ally.id]['attacks_made'] == 2
    if ranged:
        assert ally.equipment['weapons'][0]['ammo'] == 2
    counter = choice(peer, combat, await prompt(client, s, peer, host), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=host, json=counter) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    assert not a.json()['pending_save'] and not a.json()['pending_counterspell']
    final = (await client.post(url + '/reaction', headers=guest, json=attack)).json()
    assert final['reaction_effect']['attack'] == roll and final['dice_roll'] == pending['dice_roll']
    assert not final['reaction_effect']['awaiting_damage']
    damage = final['reaction_effect']['damage']
    raw = incoming['events'][0]['damage']
    expected = raw if reply == 'decline' else 0 if kind == 'shield' else raw // 2
    assert damage == expected
    for obj in (s, commander, ally, combat, peer):
        await db_session.refresh(obj)
    assert commander.hp_current == 30 - damage and commander.spell_slots['1st'] == 2
    assert commander.class_resources['superiority_dice_remaining'] == 3
    assert peer.spell_slots['4th'] == int(reply != 'counterspell')
    if ranged:
        assert ally.equipment['weapons'][0]['ammo'] == 2
    assert FRAME not in combat.turn_states[commander.id]
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    for request, headers in ((attack, guest), (guard_body, host), (defense, host), (decline, host), (counter, host)):
        if request:
            replay = await react(client, s, headers, request)
            assert not replay['pending_save'] and not replay['pending_counterspell']
            assert not replay['reaction_prompt']
    assert not (await client.post(url + '/maneuver', headers=host, json=root)).json()['pending_save']


@pytest.mark.parametrize('stage', ['defense', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_defense_and_parent_are_atomic_and_retryable(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, stage, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import defense_counterspell_service as service
    s, ward, _, combat, _, host, guest = cross_ready
    if stage == 'defense':
        root, attack, guard_body, peer, incoming = await prepare_hit(client, db_session, cross_ready, combat_server_dice)
        defense = defense_choice(ward, combat, incoming, 'shield')
        request = defense
    else:
        root, attack, guard_body, defense, _, peer, _ = await begin(client, db_session, cross_ready, combat_server_dice)
        request = choice(peer, combat, await prompt(client, s, peer, host), spell_slot_level=4)
    method = 'pay_defense_spell' if stage == 'defense' else 'settle_incoming_hit'
    effect, commit = getattr(service, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await effect(*args, **kwargs)
        raise RuntimeError('Commanded defense fault')
    async def fail_commit(db):
        if fault == 'after_commit':
            await commit(db)
        raise RuntimeError('Commanded defense fault')
    monkeypatch.setattr(service, method, fail_effect if fault == 'effect' else effect)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    with pytest.raises(RuntimeError, match='Commanded defense fault'):
        await react(client, s, host, request)
    monkeypatch.setattr(service, method, effect)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30
    assert ward.spell_slots['1st'] == (3 if stage == 'defense' and fault != 'after_commit' else 2)
    assert peer.spell_slots['4th'] == (0 if stage == 'counter' and fault == 'after_commit' else 1)
    done = await react(client, s, host, request)
    if stage == 'defense':
        assert done['pending_counterspell']
        await react(client, s, host, choice(peer, combat, await prompt(client, s, peer, host), 'decline'))
        done = await react(client, s, host, choice(peer, combat, await prompt(client, s, peer, host), spell_slot_level=4))
    assert not done['pending_save'] and not done['pending_counterspell']
    for obj in (ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0
    assert ward.class_resources['superiority_dice_remaining'] == 3 and FRAME not in combat.turn_states[ward.id]
    for body, headers in ((attack, guest), (guard_body, host), (defense, host)):
        assert not (await react(client, s, headers, body))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/maneuver', headers=host, json=root)).json()['pending_save']


@pytest.mark.parametrize('never', [False, True])
async def test_ai_takeover_finishes_original_commanded_hit(client, db_session, cross_ready,
        incoming_battle, combat_server_dice, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, ward, _, combat, _, host, guest = cross_ready
    root, attack, _, defense, _, peer, incoming = await begin(client, db_session, cross_ready, combat_server_dice)
    for obj in (s, combat, peer):
        await db_session.refresh(obj)
    if never:
        peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    for obj in (ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 - (incoming['events'][0]['damage'] if never else 0)
    assert peer.spell_slots['4th'] == int(never) and FRAME not in combat.turn_states[ward.id]
    assert not (await react(client, s, host, defense))['pending_save']
    assert not (await react(client, s, guest, attack))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/maneuver', headers=host, json=root)).json()['pending_save']
    assert incoming_battle[-1].await_count == 0


async def test_concentration_after_counter_refreshes_every_original_receipt(client, db_session, cross_ready, combat_server_dice):
    from tests.integration.test_ray_concentration import configure_ward
    s, ward, _, combat, _, host, guest = cross_ready
    root, attack, guard_body, defense, decline, peer, incoming = await begin(client, db_session,
        cross_ready, combat_server_dice, kind='absorb_elements')
    await db_session.refresh(ward)
    await configure_ward(db_session, ward)
    combat_server_dice(d20=[1], damage=[6])
    counter = choice(peer, combat, await prompt(client, s, peer, host), spell_slot_level=4)
    waiting = await react(client, s, host, counter)
    assert waiting['pending_save'] and not waiting['pending_counterspell']
    assert waiting['reaction_prompt']['trigger'] == 'failed_saving_throw'
    combat_server_dice(d20=[20], damage=[6])
    save = defense_choice(ward, combat, waiting['reaction_prompt'], 'indomitable')
    assert not (await react(client, s, host, save))['pending_save']
    for body, headers in ((attack, guest), (guard_body, host), (defense, host), (decline, host), (counter, host), (save, host)):
        replay = await react(client, s, headers, body)
        assert not replay['pending_save'] and not replay['pending_counterspell'] and not replay['reaction_prompt']
    for obj in (ward, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 - incoming['events'][0]['damage'] // 2 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 2 and ward.spell_slots['1st'] == 2
    assert FRAME not in combat.turn_states[ward.id]
    assert not (await client.post(f'/game/combat/{s.id}/maneuver', headers=host, json=root)).json()['pending_save']


@pytest.mark.parametrize('change', ['parent', 'ai_parent', 'force_end'])
async def test_changed_parent_cannot_receive_old_hit(client, db_session, cross_ready, combat_server_dice, change):
    s, ward, _, combat, _, host, _ = cross_ready
    _, _, _, defense, _, peer, _ = await begin(client, db_session, cross_ready, combat_server_dice)
    pending = await prompt(client, s, peer, host)
    for obj in (s, combat):
        await db_session.refresh(obj)
    if change == 'force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session, s, combat)
        s.combat_active = False
    else:
        states = deepcopy(combat.turn_states)
        if change == 'parent':
            states[ward.id][FRAME]['maneuver']['die'] = '1d20'
        else:
            states[ward.id]['ai_attack_continuation'] = {'target_id': 'replacement'}
        combat.turn_states = states
    await db_session.commit()
    if change != 'force_end':
        assert not (await prompt(client, s, peer, host))['options']
        await react(client, s, host, choice(peer, combat, pending, 'decline'))
    replay = await react(client, s, host, defense)
    assert replay['reaction_effect']['cancelled'] and not replay['pending_counterspell']
    for obj in (s, ward, peer, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 30 and ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    if change == 'parent':
        assert combat.turn_states[ward.id][FRAME]['maneuver']['die'] == '1d20'
    if change == 'ai_parent':
        assert combat.turn_states[ward.id]['ai_attack_continuation'] == {'target_id': 'replacement'}


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements', 'decline'])
async def test_no_counter_candidates_finishes_and_legacy_hits_still_work(client, db_session, cross_ready,
        combat_server_dice, kind):
    s, ward, _, combat, _, host, guest = cross_ready
    root, attack, guard_body, peer, incoming = await prepare_hit(client, db_session, cross_ready,
        combat_server_dice, elemental=kind == 'absorb_elements')
    peer.known_spells = peer.prepared_spells = []
    enemies = deepcopy(s.game_state['enemies'])
    enemies[-1]['known_spells'] = []
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    defense = defense_choice(ward, combat, incoming, kind)
    done = await react(client, s, host, defense)
    assert not done['pending_save'] and not done['pending_counterspell']
    final = await react(client, s, guest, attack)
    raw = incoming['events'][0]['damage']
    assert final['reaction_effect']['damage'] == (0 if kind == 'shield' else raw // 2 if kind == 'absorb_elements' else raw)
    for body in (guard_body, defense):
        assert not (await react(client, s, host, body))['pending_save']
    assert not (await client.post(f'/game/combat/{s.id}/maneuver', headers=host, json=root)).json()['pending_save']


async def test_current_controller_owns_counter_and_old_receipts(client, db_session, cross_ready, combat_server_dice):
    from services.character_control_service import set_character_control
    s, ward, ally, combat, _, host, guest = cross_ready
    _, attack, _, defense, _, peer, _ = await begin(client, db_session, cross_ready, combat_server_dice)
    pending = await prompt(client, s, peer, host)
    for obj in (s, combat, peer, ward):
        await db_session.refresh(obj)
    set_character_control(s, ward, user_id=ally.user_id)
    set_character_control(s, peer, user_id=ally.user_id)
    await db_session.commit()
    counter = choice(peer, combat, pending, spell_slot_level=4)
    url = f'/game/combat/{s.id}'
    assert pending['pending_reaction_id'] not in str((await client.get(url, headers=host)).json())
    for body in (defense, counter):
        assert (await client.post(url + '/reaction', headers=host, json=body)).status_code == 403
    assert not (await react(client, s, guest, counter))['pending_save']
    for body in (defense, counter, attack):
        assert not (await react(client, s, guest, body))['pending_save']
        assert (await client.post(url + '/reaction', headers=host, json=body)).status_code == 403


async def test_legacy_hit_without_origin_keeps_existing_defense_resolution(client, db_session, cross_ready, combat_server_dice):
    s, ward, _, combat, _, host, guest = cross_ready
    root, attack, _, _, incoming = await prepare_hit(client, db_session, cross_ready, combat_server_dice)
    states = deepcopy(combat.turn_states)
    states[ward.id]['pending_attack_reaction'].pop('commanders_origin')
    combat.turn_states = states
    await db_session.commit()
    done = await react(client, s, host, defense_choice(ward, combat, incoming, 'shield'))
    assert not done['pending_save'] and not done['pending_counterspell']
    assert (await react(client, s, guest, attack))['reaction_effect']['damage'] == 0
    assert not (await client.post(f'/game/combat/{s.id}/maneuver', headers=host, json=root)).json()['pending_save']


@pytest.mark.parametrize('enemy_counter', [False, True])
async def test_ai_command_parent_resumes_remaining_attack_without_new_plan(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, enemy_counter):
    s, combat, attacker, commander, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch)
    ward = await arm_counters(db_session, s, combat, attacker)
    ward.known_spells = ward.prepared_spells = ['Shield']
    ward.spell_slots = {'1st': 3}
    ward.derived = {**ward.derived, 'ac': 14}
    combat.entity_positions = {**combat.entity_positions, attacker.id: {'x': 5, 'y': 5}, ward.id: {'x': 5, 'y': 4}}
    if not enemy_counter:
        enemies = deepcopy(s.game_state['enemies'])
        enemies[-1]['known_spells'] = []
        s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    attack = {**defense_choice(attacker, combat, first.json()['reaction_prompt'], 'commanders_melee'), 'target_id': ward.id}
    combat_server_dice(d20=[10], damage=[3])
    await react(client, s, headers, attack)
    await db_session.refresh(combat)
    incoming = combat.turn_states[ward.id]['pending_attack_reaction']
    defense = defense_choice(ward, combat, incoming, 'shield')
    done = await react(client, s, headers, defense)
    assert not done['pending_save'] and done['ai_turn_resumable']
    for obj in (commander, ward, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 100 - (incoming['events'][0]['damage'] if enemy_counter else 0)
    assert ward.spell_slots['1st'] == 2 and commander.class_resources['superiority_dice_remaining'] == 2
    assert FRAME not in combat.turn_states[commander.id]
    assert combat.turn_states[commander.id]['attacks_made'] == 1
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200, final.text
    assert final.json()['commanders_result']['reaction_effect']['damage'] == (incoming['events'][0]['damage'] if enemy_counter else 0)
    await db_session.refresh(combat)
    assert combat.turn_states[commander.id]['attacks_made'] == 2
    assert decision.await_count == 1
