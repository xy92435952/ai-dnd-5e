"""A paid weapon hit can wait for defense against its fixed retaliation."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.combat_active_aftermath_service import FRAME
from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
from tests.integration.test_active_concentration import concentration_battle, decision  # noqa: F401
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle, attack  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def retaliation_battle(db_session, concentration_battle):
    session, _, _, _, ward, actor, _ = concentration_battle
    ward.concentration = None
    apply_armor_of_agathys_to_character(ward, spell_level=2)
    actor.known_spells, actor.prepared_spells = ['Absorb Elements', 'Shield'], []
    actor.spell_slots = {'1st': 2, '2nd': 1}
    await db_session.commit()
    return concentration_battle


@pytest.mark.parametrize('mode', ['absorb', 'decline', 'resistant', 'upcast', 'slot_lost', 'parry', 'armor_depleted', 'source_armor'])
async def test_fixed_retaliation_waits_for_one_choice_and_never_repeats_the_hit(client, db_session,
        retaliation_battle, combat_server_dice, monkeypatch, mode):
    session, _, combat, headers, ward, actor, _ = retaliation_battle
    if mode == 'resistant': actor.derived = {**actor.derived, 'resistances': ['cold']}
    if mode == 'upcast': actor.spell_slots = {'1st': 0, '2nd': 1}
    if mode == 'parry': ward.class_resources = {**ward.class_resources, 'maneuvers_known': ['parry'], 'superiority_dice_remaining': 4}
    if mode == 'armor_depleted': apply_armor_of_agathys_to_character(ward, spell_level=1)
    if mode == 'source_armor': apply_armor_of_agathys_to_character(actor, spell_level=2)
    await db_session.commit()
    import services.combat_attack_damage_service as damage_service
    rolled = Mock(wraps=damage_service.roll_pending_damage)
    monkeypatch.setattr(damage_service, 'roll_pending_damage', rolled)
    combat_server_dice(d20=[10], damage=[8])
    waiting, request = await roll_damage(client, retaliation_battle)
    url = f'/game/combat/{session.id}'
    old_defense = None
    if mode == 'parry':
        old_defense = choice(ward, combat, waiting['reaction_prompt'], 'parry')
        combat_server_dice(damage=[1])
        done = await client.post(url + '/reaction', headers=headers, json=old_defense)
        assert done.status_code == 200 and done.json()['pending_retaliation'], done.text
        waiting = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert waiting['pending_retaliation'] and waiting['pending_save'] and not waiting['pending_damage']
    assert not waiting['pending_concentration'] and FRAME not in str(waiting)
    reflected = waiting['target_state']['retaliation']
    assert reflected['awaiting_damage'] and reflected['damage'] is None
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.hp_current == 30
    ward_hp, ward_temp = ward.hp_current, ward.class_resources.get('temporary_hp', 0)
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][actor.id]['pending_attack_reaction']
    levels = [2] if mode == 'upcast' else [1, 2]
    assert [(item['type'], item['spell_slot_level']) for item in prompt['options']] == [
        ('absorb_elements', level) for level in levels]
    assert snapshot['turn_states'][actor.id]['pending_attack']['pending_retaliation']
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == waiting
    if mode == 'slot_lost':
        actor.spell_slots = {'1st': 0, '2nd': 0}
        await db_session.commit()
        denied = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'absorb_elements'))
        assert denied.status_code == 409
    kind = 'decline' if mode in {'decline', 'slot_lost'} else 'absorb_elements'
    answer = choice(actor, combat, prompt, kind)
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    done = replies[0].json()
    assert not done['pending_save'] and done['combat_revision'] == waiting['combat_revision'] + 1
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert not root['pending_retaliation'] and not root['pending_concentration']
    assert root['damage_rolls'] == waiting['damage_rolls'] and rolled.call_count == 1
    assert root['total_damage'] == waiting['total_damage']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    expected = reflected['base_damage'] if kind == 'decline' else reflected['base_damage'] // 2
    assert root['target_state']['retaliation']['damage'] == expected
    assert actor.hp_current == (30 if mode == 'source_armor' else 30 - expected)
    assert ward.hp_current == ward_hp and ward.class_resources.get('temporary_hp', 0) == ward_temp
    assert FRAME not in str(combat.turn_states)
    assert bool(combat.turn_states[actor.id].get('reaction_used')) == (kind == 'absorb_elements')
    if kind == 'absorb_elements':
        assert actor.class_resources['absorb_elements']['damage_dice'] == ('2d6' if mode == 'upcast' else '1d6')
        assert actor.spell_slots['2nd' if mode == 'upcast' else '1st'] == (0 if mode == 'upcast' else 1)
    if old_defense:
        replay = (await client.post(url + '/reaction', headers=headers, json=old_defense)).json()
        assert not replay['pending_save'] and not replay['reaction_effect']['incoming_attack']['target_state']['retaliation']['awaiting_damage']
        assert replay['dice_result']['incoming_attack']['target_state']['retaliation']['damage'] == expected


@pytest.mark.parametrize('first', ['main_save', 'retaliation'])
async def test_retaliation_defense_then_source_save_keeps_other_saved_concentration(client, db_session,
        retaliation_battle, combat_server_dice, first):
    session, _, combat, headers, ward, actor, _ = retaliation_battle
    ward.concentration, actor.concentration = 'Web', 'Bless'
    actor.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, retaliation_battle)
    assert waiting['pending_concentration'] and waiting['pending_retaliation']
    url = f'/game/combat/{session.id}'
    requests = []
    order = ['main_save', 'retaliation', 'source_save'] if first == 'main_save' else ['retaliation', 'source_save', 'main_save']
    for stage in order:
        snapshot = (await client.get(url, headers=headers)).json()
        if stage == 'retaliation':
            answer = choice(actor, combat, snapshot['turn_states'][actor.id]['pending_attack_reaction'], 'absorb_elements')
            combat_server_dice(d20=[1])
        else:
            current = ward if stage == 'main_save' else actor
            answer = decision(current, combat, snapshot['turn_states'][current.id]['pending_indomitable'])
            combat_server_dice(d20=[20])
        requests.append(answer)
        done = await client.post(url + '/reaction', headers=headers, json=answer)
        assert done.status_code == 200, done.text
        root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
        assert root['pending_save'] == (stage != order[-1])
        if stage == 'retaliation':
            assert not root['pending_retaliation'] and root['pending_concentration']
            assert root['turn_state']['pending_attack']['pending_concentration']
            assert not root['turn_state']['pending_attack']['pending_retaliation']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.hp_current == 25 and actor.concentration == 'Bless' and ward.concentration == 'Web'
    assert actor.class_resources['indomitable_remaining'] == ward.class_resources['indomitable_remaining'] == 0
    assert root['concentration_check']['indomitable'] and root['target_state']['retaliation']['concentration_check']['indomitable']
    for answer in requests:
        old = await client.post(url + '/reaction', headers=headers, json=answer)
        assert old.status_code == 200 and not old.json()['pending_save'] and not old.json()['pending_retaliation']
        if answer['reaction_type'] == 'absorb_elements':
            assert old.json()['dice_result']['retaliation']['concentration_check']['indomitable']


@pytest.mark.parametrize('phase,stage', [('damage', 'before'), ('damage', 'after'), ('choice', 'before'), ('choice', 'after')])
async def test_commit_fault_retries_original_fixed_damage_once(client, db_session, retaliation_battle,
        combat_server_dice, monkeypatch, phase, stage):
    import api.combat.attack_rolls as rolls
    import services.combat_active_retaliation_service as retaliation
    session, _, combat, headers, _, actor, _ = retaliation_battle
    combat_server_dice(d20=[10], damage=[8])
    url = f'/game/combat/{session.id}'
    if phase == 'damage':
        hit = await attack(client, retaliation_battle)
        request, suffix, module = {'pending_attack_id': hit['pending_attack_id']}, '/damage-roll', rolls
    else:
        waiting, _ = await roll_damage(client, retaliation_battle)
        request, suffix, module = choice(actor, combat, waiting['reaction_prompt'], 'absorb_elements'), '/reaction', retaliation
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('active retaliation commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='active retaliation commit fault'):
        await client.post(url + suffix, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    done = await client.post(url + suffix, headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert (await client.post(url + suffix, headers=headers, json=request)).json() == done.json()
    await db_session.refresh(actor)
    assert actor.hp_current == (30 if phase == 'damage' else 25)
    assert actor.spell_slots['1st'] == (2 if phase == 'damage' else 1)


@pytest.mark.parametrize('mode', ['ranged', 'immune', 'used_reaction', 'no_slot', 'unknown'])
async def test_ineligible_absorption_does_not_hold_the_attack(client, db_session, retaliation_battle,
        combat_server_dice, mode):
    session, _, combat, _, ward, actor, body = retaliation_battle
    if mode == 'ranged':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 5}}
        body['action_type'] = 'ranged'
    if mode == 'immune': actor.derived = {**actor.derived, 'immunities': ['cold']}
    if mode == 'used_reaction': combat.turn_states = {**combat.turn_states, actor.id: {'reaction_used': True}}
    if mode == 'no_slot': actor.spell_slots = {}
    if mode == 'unknown': actor.known_spells = ['Shield']
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[8])
    done, _ = await roll_damage(client, retaliation_battle)
    assert not done['pending_retaliation'] and not done['pending_save']
    await db_session.refresh(actor)
    assert actor.hp_current == (30 if mode in {'ranged', 'immune'} else 20)


@pytest.mark.parametrize('kind', ['shield', 'parry', 'uncanny_dodge', 'cutting_words_damage', 'hellish_rebuke'])
async def test_fixed_retaliation_cannot_borrow_attack_only_defenses(client, db_session,
        retaliation_battle, combat_server_dice, kind):
    session, _, combat, headers, _, actor, _ = retaliation_battle
    combat_server_dice(d20=[10], damage=[8])
    waiting, _ = await roll_damage(client, retaliation_battle)
    url = f'/game/combat/{session.id}'
    refused = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, waiting['reaction_prompt'], kind))
    assert refused.status_code == 409, refused.text
    await db_session.refresh(actor)
    assert actor.hp_current == 30 and actor.spell_slots['1st'] == 2


async def test_retaliation_choice_follows_current_source_controller_and_is_private(client, db_session,
        retaliation_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = retaliation_battle
    guest = User(id=str(uuid4()), username='active-retaliation-guest', password_hash='not-a-login')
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
    combat_server_dice(d20=[10], damage=[8])
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert hit.status_code == 200, hit.text
    request = {'pending_attack_id': hit.json()['pending_attack_id']}
    waiting = await client.post(url + '/damage-roll', headers=guest_headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_retaliation']
    prompt = waiting.json()['reaction_prompt']
    answer = choice(actor, combat, prompt, 'absorb_elements')
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    snapshot = (await client.get(url, headers=host)).json()
    assert 'pending_attack_reaction' not in str(snapshot['turn_states'].get(actor.id, {}))
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert all(FRAME not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=request)).status_code == 403
    root = (await client.post(url + '/damage-roll', headers=host, json=request)).json()
    assert root['actor_state']['hp_current'] == 25 and root['target_state']['retaliation']['damage'] == 5
    assert (await client.post(url + '/reaction', headers=host, json=answer)).json() == done.json()
