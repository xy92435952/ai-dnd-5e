"""A confirmed Ready melee hit owns its locked Armor of Agathys retaliation."""
from copy import deepcopy

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare
from tests.integration.test_ready_damage_defense import replace_ready
from tests.integration.test_indomitable_hazards import choice
from tests.integration.test_banishment_return_hazards import turn_hazard_battle, hazard_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


async def setup(client, db, battle, turn_intent, *, kind='character', armor_level=1):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    session, caster, combat, headers, _, ward = battle
    url, move, source = await prepare(client, db, battle, turn_intent, caster_kind=kind)
    await replace_ready(db, battle, source, '灵能之触', 1)
    await db.refresh(ward)
    ward.known_spells = []
    apply_armor_of_agathys_to_character(ward, spell_level=armor_level)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 5}, source: {'x': 5, 'y': 5}}
    move.update(to_x=5, to_y=6)
    await db.commit()
    return url, move, source


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['depleted', 'retained', 'zero', 'miss', 'shield', 'ranged', 'save',
    'cold_resistance', 'cold_immunity', 'caster_down', 'defender_down'])
async def test_ready_melee_hit_retaliates_even_when_it_depletes_armor(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, armor_level=2 if mode == 'retained' else 1)
    if mode in {'ranged', 'save'}:
        await replace_ready(db_session, shield_battle, source,
            '火焰射线' if mode == 'ranged' else '枯萎', 0 if mode == 'ranged' else 4)
    if mode == 'shield':
        ward.known_spells = ['Shield']
    if mode == 'zero':
        ward.derived = {**ward.derived, 'immunities': ['necrotic']}
    if mode == 'defender_down':
        ward.hp_current = 1
    if mode in {'cold_resistance', 'cold_immunity', 'caster_down'}:
        if kind == 'character':
            caster.derived = {**caster.derived,
                **({'resistances': ['cold']} if mode == 'cold_resistance' else
                    {'immunities': ['cold']} if mode == 'cold_immunity' else {})}
            if mode == 'caster_down': caster.hp_current = 2
        else:
            enemy = deepcopy(session.game_state['enemies'][0])
            enemy.update(**({'resistances': ['cold']} if mode == 'cold_resistance' else
                {'immunities': ['cold']} if mode == 'cold_immunity' else {'hp_current': 2}))
            session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    hp_before = caster.hp_current if kind == 'character' else session.game_state['enemies'][0]['hp_current']
    combat_server_dice(d20=[1 if mode == 'miss' else 10 if mode == 'shield' else 15], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    if mode == 'shield':
        assert done.status_code == 200, done.text
        done = await client.post(url+'/reaction', headers=headers,
            json=choice(ward, combat, done.json()['reaction_prompt'], 'shield'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for obj in (session, caster, ward):
        await db_session.refresh(obj)
    hp_after = caster.hp_current if kind == 'character' else session.game_state['enemies'][0]['hp_current']
    amount = (0 if mode in {'miss', 'shield', 'ranged', 'save', 'cold_immunity'} else
        2 if mode == 'cold_resistance' else 10 if mode == 'retained' else 5)
    assert hp_after == max(0, hp_before - amount)
    ready = (done.json().get('movement_result') or done.json())['ready_action_results'][0]
    reflected = (ready.get('target_state') or {}).get('retaliation')
    if mode in {'miss', 'shield', 'ranged', 'save'}:
        assert not reflected
    else:
        assert reflected['damage'] == amount
        assert ready['actor_state']['hp_current'] == hp_after
    if mode == 'depleted': assert ward.hp_current == 96
    if mode == 'defender_down': assert ward.hp_current == 0
    if mode in {'retained', 'zero'}: assert ward.hp_current == 100
    replay = await client.post(url+'/move', headers=headers, json=move)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    assert replay.json()['ready_action_results'][0]['target_state'] == ready['target_state']


async def setup_concentration(client, db, battle, turn_intent):
    from services.character_control_service import set_character_control
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    from services.dnd_rules import calc_derived
    from tests.integration.test_banishment_return_ready_damage import setup as return_setup
    session, caster, combat, headers, _, ward = battle
    url, move, source, passenger = await return_setup(client, db, battle, turn_intent)
    await replace_ready(db, battle, source, '吸血鬼之触', 3)
    await db.refresh(ward)
    caster.char_class, caster.subclass, caster.level = 'Fighter', 'Eldritch Knight', 13
    caster.hp_current = 100
    caster.derived = {**calc_derived('Fighter', 13, caster.ability_scores, 'Eldritch Knight'), 'hp_max': 100}
    caster.class_resources = {'indomitable_remaining': 2}
    caster.spell_slots = {'3rd': 1}
    set_character_control(session, caster, user_id=caster.user_id)
    ready = deepcopy(combat.turn_states[caster.id]['ready_action'])
    ready.update(slot_key='3rd', slots_remaining=1, character_level=13)
    combat.turn_states = {**combat.turn_states, caster.id: {**combat.turn_states[caster.id], 'ready_action': ready}}
    apply_armor_of_agathys_to_character(ward, spell_level=1)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 5}, source: {'x': 5, 'y': 5}}
    move.update(to_x=5, to_y=6)
    await db.commit()
    return url, move, passenger


@pytest.mark.parametrize('keep', [False, True])
@pytest.mark.parametrize('temporary', [0, 10])
async def test_contact_concentration_continues_target_save_then_return_without_recasting(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, keep, temporary):
    import asyncio
    from unittest.mock import Mock
    import services.spell_service as spells
    session, caster, combat, headers, _, ward = shield_battle
    url, move, passenger = await setup_concentration(client, db_session, shield_battle, combat_turn_intent)
    from services.dnd_character_rules import set_temporary_hp, get_temporary_hp
    set_temporary_hp(caster, temporary, source='contact-test')
    await db_session.commit()
    expected_hp = 100 if temporary else 95
    rolled = Mock(wraps=spells.roll_dice)
    monkeypatch.setattr(spells, 'roll_dice', rolled)
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == caster.id and prompt['damage_applied'], first.text
    for obj in (caster, ward, combat): await db_session.refresh(obj)
    assert caster.hp_current == expected_hp and ward.hp_current == 96 and rolled.call_count == 1
    answer = choice(caster, combat, prompt, 'indomitable' if keep else 'decline')
    combat_server_dice(d20=[20, 1] if keep else [1], damage=[3])
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    ward_prompt = a.json()['reaction_prompt']
    assert ward_prompt['reactor_character_id'] == ward.id, a.text
    ward_choice = choice(ward, combat, ward_prompt, 'decline')
    arrival = await client.post(url+'/reaction', headers=headers, json=ward_choice)
    assert arrival.status_code == 200 and arrival.json()['reaction_prompt']['reactor_character_id'] == passenger.id, arrival.text
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, arrival.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for obj in (caster, ward, passenger, combat): await db_session.refresh(obj)
    assert caster.hp_current == expected_hp and ward.hp_current == 96 and passenger.hp_current == 57
    assert get_temporary_hp(caster) == (5 if temporary else 0)
    assert caster.concentration == ('吸血鬼之触' if keep else None)
    assert caster.class_resources['indomitable_remaining'] == (1 if keep else 2)
    assert caster.spell_slots == {'3rd': 1} and rolled.call_count == 1
    for request in (answer, ward_choice):
        old = await client.post(url+'/reaction', headers=headers, json=request)
        assert old.status_code == 200 and not old.json()['pending_movement'], old.text
        assert not old.json().get('pending_concentration') and not old.json().get('pending_save')
    replay = await client.post(url+'/move', headers=headers, json=move)
    ready = replay.json()['ready_action_results'][0]
    assert ready['actor_state']['hp_current'] == expected_hp
    assert ready['actor_state']['temporary_hp'] == (5 if temporary else 0)
    assert ready['target_state']['retaliation']['concentration_check']['broke'] is (not keep)


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_contact_survives_shield_decline_then_words_and_updates_old_receipt(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, kind):
    from services.character_control_service import set_character_control
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    ward.char_class, ward.subclass, ward.level = 'Bard', 'Lore', 10
    ward.known_spells = ['Shield']
    ward.derived = {**calc_derived('Bard', 10, ward.ability_scores, 'Lore'), 'hp_max': 100, 'ac': 15}
    ward.class_resources = {**ward.class_resources, 'bardic_inspiration_remaining': 3}
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    shield = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    damage = await client.post(url+'/reaction', headers=headers, json=shield)
    assert damage.status_code == 200 and damage.json()['reaction_prompt']['resolution_stage'] == 'before_damage', damage.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(ward, combat, damage.json()['reaction_prompt'], 'cutting_words_damage'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 99 and ward.class_resources['bardic_inspiration_remaining'] == 2
    old = await client.post(url+'/reaction', headers=headers, json=shield)
    assert old.status_code == 200 and not old.json()['pending_movement'], old.text
    assert old.json()['target_state']['retaliation']['damage'] == 5
    assert old.json()['damage'] == 6 and old.json()['target_new_hp'] == 99


@pytest.mark.parametrize('changed', ['event', 'parent', 'target', 'turn'])
async def test_contact_save_rejects_detached_binding_before_spending(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, changed):
    from services.combat_movement_frame_service import movement_frame, save_movement_frame
    from services.combat_ready_spell_hit_service import FRAME
    session, caster, combat, headers, _, ward = shield_battle
    url, move, passenger = await setup_concentration(client, db_session, shield_battle, combat_turn_intent)
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    original = deepcopy(combat.turn_states)
    if changed == 'parent':
        parent = deepcopy(movement_frame(combat, ward.id, 0))
        parent['ready_actions'][-1]['actor_id'] = 'wrong-caster'
        save_movement_frame(combat, ward.id, parent)
    else:
        states = deepcopy(combat.turn_states)
        frame = states[caster.id][FRAME]
        if changed == 'event': frame['context']['contact']['event_id'] = 'wrong-event'
        if changed == 'target': frame['target_id'] = passenger.id
        if changed == 'turn': frame['turn_token'] = 'wrong-turn'
        combat.turn_states = states
    await db_session.commit()
    answer = choice(caster, combat, first.json()['reaction_prompt'], 'indomitable')
    bad = await client.post(url+'/reaction', headers=headers, json=answer)
    assert bad.status_code == 409, bad.text
    await db_session.refresh(caster)
    assert caster.hp_current == 95 and caster.class_resources['indomitable_remaining'] == 2
    combat.turn_states = original
    await db_session.commit()
    combat_server_dice(d20=[20, 20])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text


@pytest.mark.parametrize('after_commit', [False, True])
async def test_contact_save_commit_fault_preserves_damage_and_original_request(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service as boundary
    session, caster, combat, headers, _, ward = shield_battle
    url, move, passenger = await setup_concentration(client, db_session, shield_battle, combat_turn_intent)
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    for obj in (caster, ward, combat, session): await db_session.refresh(obj)
    before = (deepcopy(caster.class_resources), deepcopy(combat.turn_states), deepcopy(session.game_state))
    answer = choice(caster, combat, first.json()['reaction_prompt'], 'indomitable')
    commit = boundary.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(boundary.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('contact commit fault')
    monkeypatch.setattr(boundary, 'commit_revisioned', fail)
    combat_server_dice(d20=[20, 20])
    with pytest.raises(RuntimeError, match='contact commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(boundary, 'commit_revisioned', commit)
    for obj in (caster, ward, combat, session): await db_session.refresh(obj)
    if not after_commit:
        assert (caster.class_resources, combat.turn_states, session.game_state) == before
    assert caster.hp_current == 95 and ward.hp_current == 96
    combat_server_dice(d20=[20, 20])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(caster)
    assert caster.class_resources['indomitable_remaining'] == 1
    assert caster.hp_current == 95 and caster.spell_slots == {'3rd': 1}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('who', ['caster', 'ward', 'same-caster', 'same-ward'])
async def test_saved_contact_never_checks_a_replacement_concentration(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, who):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
    session, caster, combat, headers, _, ward = shield_battle
    url, move, passenger = await setup_concentration(client, db_session, shield_battle, combat_turn_intent)
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    caster_side = who.endswith('caster')
    changed = caster if caster_side else ward
    for obj in (changed, session, combat): await db_session.refresh(obj)
    replacement = changed.concentration if who.startswith('same-') else 'Bless'
    await set_concentration_with_cleanup(db_session, session, changed, replacement)
    await db_session.commit()
    combat_server_dice(d20=[20] if caster_side else [1], damage=[3])
    answer = choice(caster, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    if not caster_side:
        assert done.json()['reaction_prompt']['reactor_character_id'] == passenger.id, done.text
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
        done = await client.post(url+'/reaction', headers=headers,
            json=choice(passenger, combat, done.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(changed)
    assert changed.concentration == replacement
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 200


async def test_contact_choice_follows_current_controller_and_ws_privacy(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, ward = shield_battle
    url, move, passenger = await setup_concentration(client, db_session, shield_battle, combat_turn_intent)
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    for obj in (session, caster, ward): await db_session.refresh(obj)
    host_id = caster.user_id
    guest = User(id=str(uuid4()), username='ready-contact-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, host_id
    caster.user_id = guest.id
    ward.is_player, ward.user_id = True, host_id
    set_character_control(session, caster, user_id=guest.id)
    set_character_control(session, ward, user_id=host_id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id, character_id=ward.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=caster.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    mine = (await client.get(url, headers=guest_headers)).json()
    host = (await client.get(url, headers=headers)).json()
    assert mine['turn_states'][caster.id]['pending_indomitable']['pending_reaction_id'] == first.json()['reaction_prompt']['pending_reaction_id']
    assert not host['turn_states'][caster.id].get('pending_indomitable')
    answer = choice(caster, combat, first.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_id, guest.id]))
    combat_server_dice(d20=[20])
    done = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json()['remaining_slots'] == {'3rd': 1}
    packets = [call.args[2] for call in sent.await_args_list]
    assert {call.args[1] for call in sent.await_args_list} == {host_id, guest.id}
    for packet in packets:
        assert packet['combat_revision'] == done.json()['combat_revision']
        assert packet['combat']['entities'][caster.id]['hp_current'] == 95
        assert packet['combat']['entities'][ward.id]['hp_current'] == 96
    for data in [mine, host, done.json(), *packets]:
        for private in ('ready_contact', 'ready_spell_contact', 'pending_ready_spell_hit', '_concentration_instance'):
            assert private not in str(data)


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
async def test_obsolete_contact_save_after_absence_closes_without_spending(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, status):
    from tests.integration.test_banishment_defense_recovery import mark_absent
    session, caster, combat, headers, _, ward = shield_battle
    url, move, passenger = await setup_concentration(client, db_session, shield_battle, combat_turn_intent)
    combat_server_dice(d20=[15, 1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    await mark_absent(db_session, session, combat, caster, status)
    caster.concentration = None
    await db_session.commit()
    combat_server_dice(d20=[20])
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(caster, combat, first.json()['reaction_prompt'], 'indomitable'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(caster)
    assert caster.hp_current == 95 and caster.class_resources['indomitable_remaining'] == 2
    assert done.json()['reaction_effect']['concentration_check']['cancelled']


@pytest.mark.parametrize('hazard', [False, True])
async def test_actual_arrival_ready_contact_resumes_original_end_turn(client, db_session, turn_hazard_battle,
        combat_server_dice, hazard):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    from services.dnd_rules import calc_derived
    from tests.integration.test_banishment_return_ready import prepare as prepare_arrival, event
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare_arrival(db_session, turn_hazard_battle, action='spell', hazard=hazard)
    ready = build_ready_spell_payload(actor_id=hero.id, actor_name=hero.name, target_id=ward.id,
        target_name=ward.name, spell_name='吸血鬼之触', spell_level=3, slot_already_consumed=True,
        slot_key='3rd', slots_remaining=1)
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Eldritch Knight', 13
    hero.derived = {**calc_derived('Fighter', 13, hero.ability_scores, 'Eldritch Knight'), 'hp_max': 60}
    hero.known_spells, hero.spell_slots = ['Vampiric Touch'], {'3rd': 1}
    hero.concentration = ready['concentration_spell_name']
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'ready_action': ready}}
    apply_armor_of_agathys_to_character(ward, spell_level=1)
    await db_session.commit()
    combat_server_dice(d20=[1, 15, 1] if hazard else [15, 1], damage=[3])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    requests = [('/end-turn', command)]
    if hazard:
        answer = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
        requests.append(('/reaction', answer))
        first = await client.post(url+'/reaction', headers=headers, json=answer)
        assert first.status_code == 200, first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_spell')
    requests.append(('/reaction', release))
    contact = await client.post(url+'/reaction', headers=headers, json=release)
    assert contact.status_code == 200 and contact.json()['reaction_prompt']['reactor_character_id'] == hero.id, contact.text
    answer = choice(hero, combat, contact.json()['reaction_prompt'], 'decline')
    requests.append(('/reaction', answer))
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('reaction_prompt'), done.text
    for obj in (hero, ward, combat): await db_session.refresh(obj)
    assert hero.hp_current == 55 and ward.hp_current == (53 if hazard else 56)
    assert event(combat, ward)['status'] == 'complete'
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    assert not hero.concentration and hero.spell_slots == {'3rd': 1}
    for path, req in requests:
        replay = await client.post(url+path, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json().get('reaction_prompt'), replay.text
        assert not replay.json().get('pending_movement') and not replay.json().get('pending_concentration')
