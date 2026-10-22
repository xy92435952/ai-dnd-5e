"""Paid attack spells pause before damage and survive retries and controller changes."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from models import Character
from services.dnd_rules import calc_derived
from services.combat_spell_hit_reaction_service import FRAME, STAGE
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def shield_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Fighter', 'Eldritch Knight', 10
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Fighter', 10, caster.ability_scores, 'Eldritch Knight')
    caster.cantrips = ['Shocking Grasp', 'Fire Bolt']
    caster.known_spells = ['Shield']
    caster.class_resources = {}
    ward = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=False,
        name='Shield defender', char_class='Wizard', race='Human', level=5, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 15, 'speed': 30},
        known_spells=['护盾术'], spell_slots={'1st': 3},
        conditions=[], condition_durations={}, class_resources={'sentinel': 'defender'}, equipment={})
    db_session.add(ward)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id]}
    combat.turn_order = [combat.turn_order[0], {'character_id': ward.id, 'name': ward.name}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 5}, 'target': {'x': 1, 'y': 1}}
    body.update(spell_name='电击抓握', spell_level=0, target_ids=[ward.id])
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def start(client, battle):
    session, _, _, headers, body, _ = battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert waiting.status_code == 200, waiting.text
    return url, request, waiting.json()


def choice(ward, combat, prompt, kind='shield'):
    return {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['attacker_id']}


@pytest.mark.parametrize('mode', ['block', 'ranged', 'decline', 'still_hit', 'critical', 'resources_lost', 'reaction_lost'])
async def test_shield_before_damage_preserves_attack_and_replay(client, db_session, shield_battle,
        combat_server_dice, monkeypatch, mode):
    session, caster, combat, headers, body, ward = shield_battle
    if mode == 'ranged':
        body['spell_name'] = '火焰射线'
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 9, 'y': 5}}
        await db_session.commit()
    import services.spell_service as damage_service
    damage_dice = Mock(wraps=damage_service.roll_dice)
    monkeypatch.setattr(damage_service, 'roll_dice', damage_dice)
    combat_server_dice(d20=[20 if mode == 'critical' else 19 if mode == 'still_hit' else 10], damage=[3])
    url, request, waiting = await start(client, shield_battle)
    assert waiting['pending_defense'] and waiting['pending_save']
    assert '护盾术' in waiting['narration'] and FRAME not in str(waiting)
    assert damage_dice.call_count == 0
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == waiting
    snapshot = (await client.get(url, headers=headers)).json()
    assert FRAME not in str(snapshot)
    saved = snapshot['turn_states'][caster.id]['pending_spell']
    assert saved['pending_defense'] and saved['slot_already_consumed']
    original_roll = deepcopy(saved['attack_roll'])
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == STAGE and 'pending_spell_id' not in prompt
    assert [o['type'] for o in prompt['options']] == ['shield']
    assert prompt['is_ranged'] == (mode == 'ranged')
    await db_session.refresh(combat)
    if mode == 'resources_lost': ward.spell_slots = {'1st': 0}
    if mode == 'reaction_lost':
        combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    await db_session.commit()
    answer = choice(ward, combat, prompt, 'decline' if mode in {'decline', 'resources_lost', 'reaction_lost'} else 'shield')
    if mode in {'resources_lost', 'reaction_lost'}:
        failed = await client.post(url + '/reaction', headers=headers, json={**answer, 'reaction_type': 'shield'})
        assert failed.status_code == 409
        fallback = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert fallback['can_react'] and not fallback['options']
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    blocked = mode in {'block', 'ranged'}
    assert result['reaction_effect']['hit_blocked'] == blocked
    assert result['damage'] == (0 if blocked else 12 if mode == 'critical' else 6)
    assert result['class_resources'] == result['reaction_effect']['class_resources'] == {'sentinel': 'defender'}
    assert result['caster_state']['class_resources'] == {}
    assert result['target_state']['spell_slots'] == result['remaining_slots']
    assert not result['pending_save'] and not result['pending_defense']
    assert result['dice_result']['attack']['d20'] == original_roll['d20']
    assert result['dice_result']['attack'].get('d20_rolls') == original_roll.get('d20_rolls')
    assert bool(damage_dice.call_count) == (not blocked)
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - result['damage']
    assert ward.spell_slots['1st'] == (0 if mode == 'resources_lost' else 3 if mode in {'decline', 'reaction_lost'} else 2)
    assert ('shield_spell' in result['target_state']['conditions']) == (mode in {'block', 'ranged', 'still_hit', 'critical'})
    assert caster.spell_slots == {'1st': 3}
    assert combat.turn_states[caster.id]['action_used'] and combat.turn_states[caster.id]['war_magic_ready']
    assert not combat.turn_states[caster.id].get(FRAME) and not combat.turn_states[caster.id].get('pending_spell')
    root = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert root.status_code == 200 and root.json()['damage'] == result['damage'], root.text
    assert not root.json()['pending_defense'] and FRAME not in str(root.json())
    assert root.json()['remaining_slots'] == caster.spell_slots


@pytest.mark.parametrize('mode', ['miss', 'no_slot', 'no_spell', 'used', 'incapacitated'])
async def test_no_defensive_choice_when_unavailable(client, db_session, shield_battle, combat_server_dice, mode):
    _, _, combat, _, _, ward = shield_battle
    if mode == 'no_slot': ward.spell_slots = {'1st': 0}
    if mode == 'no_spell': ward.known_spells = []
    if mode == 'used': combat.turn_states = {ward.id: {'reaction_used': True}}
    if mode == 'incapacitated': ward.conditions = ['incapacitated']
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'miss' else 10], damage=[3])
    _, _, result = await start(client, shield_battle)
    assert not result.get('pending_defense') and result['damage'] == (0 if mode == 'miss' else 6)


@pytest.mark.parametrize('step', ['cast', 'defense'])
@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('attack_d20', [10, 19])
async def test_commit_failures_recover_paid_cast_and_shield_once(client, db_session, shield_battle,
        combat_server_dice, monkeypatch, step, when, attack_d20):
    import api.combat.spell_rolls as endpoint
    import services.combat_spell_hit_reaction_service as continuation
    _, caster, combat, headers, body, ward = shield_battle
    # A paid attack spell exercises the distinct resources on both characters.
    caster.char_class, caster.subclass = 'Cleric', None
    caster.ability_scores = {**caster.ability_scores, 'wis': 16}
    caster.derived = calc_derived('Cleric', 10, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Inflict Wounds']
    body.update(spell_name='灵能之触', spell_level=1)
    await db_session.commit()
    combat_server_dice(d20=[attack_d20], damage=[3])
    url = f'/game/combat/{caster.session_id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    confirm = {'pending_spell_id': prepared.json()['pending_spell_id']}
    request, path, service = confirm, '/spell-confirm', endpoint
    if step == 'defense':
        staged = await client.post(url + path, headers=headers, json=confirm)
        assert staged.status_code == 200 and staged.json()['pending_defense'], staged.text
        snapshot = (await client.get(url, headers=headers)).json()
        request = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
        path, service = '/reaction', continuation
    original = service.commit_revisioned
    async def fail(db, session, **kwargs):
        if when == 'after': await original(db, session, **kwargs)
        raise RuntimeError('spell Shield commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='spell Shield commit fault'):
        await client.post(url + path, headers=headers, json=request)
    monkeypatch.setattr(service, 'commit_revisioned', original)
    done = await client.post(url + path, headers=headers, json=request)
    assert done.status_code == 200, done.text
    if step == 'cast':
        snapshot = (await client.get(url, headers=headers)).json()
        done = await client.post(url + '/reaction', headers=headers,
            json=choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction']))
        assert done.status_code == 200, done.text
    root = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    damage = 0 if attack_d20 == 10 else 9
    assert root.status_code == 200 and root.json()['damage'] == damage, root.text
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert caster.spell_slots == ward.spell_slots == {'1st': 2}
    assert ward.hp_current == 100 - damage and combat.turn_states[caster.id]['action_used']


@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_absorb_rider_survives_a_blocked_spell_hit(client, db_session, shield_battle, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shield_battle
    token = f'1:0:{caster.id}'
    rider = {'combat_id': str(combat.id), 'cast_id': str(uuid4()), 'cast_turn_token': '0:2:target',
        'eligible_turn_token': token, 'slot_level': 1, 'damage_type': 'fire', 'damage_dice': '1d6'}
    caster.class_resources = {'absorb_elements': rider}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url, confirm, waiting = await start(client, shield_battle)
    assert waiting['pending_defense']
    await db_session.refresh(caster)
    assert caster.class_resources['absorb_elements'] == rider
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], kind)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    await db_session.refresh(caster)
    assert ('absorb_elements' in caster.class_resources) == (kind == 'shield')
    assert done.json()['damage'] == (0 if kind == 'shield' else 9)
    if kind == 'decline': assert done.json()['dice_detail']['hit_rider_rolls'][0]['rolls'] == [3]
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json()['damage'] == done.json()['damage']


@pytest.mark.parametrize('kind', ['quickened', 'concentration'])
async def test_paid_spell_state_is_reused_without_reapplying_costs(client, db_session, shield_battle,
        combat_server_dice, monkeypatch, kind):
    import services.combat_spell_confirm_service as service
    _, caster, combat, headers, body, ward = shield_battle
    caster.char_class, caster.subclass = ('Sorcerer', 'Draconic Bloodline') if kind == 'quickened' else ('Wizard', None)
    caster.ability_scores = {**caster.ability_scores, 'cha': 16}
    caster.derived = calc_derived(caster.char_class, 10, caster.ability_scores, caster.subclass)
    caster.class_resources = {'sorcery_points': 3} if kind == 'quickened' else {}
    if kind == 'quickened':
        body.update(metamagic='quickened')
    else:
        body.update(spell_name='吸血鬼之触', spell_level=3)
        caster.known_spells = ['Vampiric Touch']
        caster.spell_slots = {'3rd': 2}
        caster.concentration = 'old concentration'
    begin_concentration = AsyncMock(wraps=service.set_concentration_with_cleanup)
    monkeypatch.setattr(service, 'set_concentration_with_cleanup', begin_concentration)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url, confirm, waiting = await start(client, shield_battle)
    assert waiting['pending_defense']
    await db_session.refresh(caster)
    if kind == 'quickened': assert caster.class_resources['sorcery_points'] == 1
    else:
        assert caster.spell_slots == {'3rd': 1} and caster.concentration == '吸血鬼之触'
        assert begin_concentration.await_count == 1
    snapshot = (await client.get(url, headers=headers)).json()
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction']))
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    if kind == 'quickened':
        assert caster.class_resources['sorcery_points'] == 1
        assert combat.turn_states[caster.id]['bonus_action_used'] and not combat.turn_states[caster.id]['action_used']
    else:
        assert caster.spell_slots == {'3rd': 1} and caster.concentration == '吸血鬼之触'
        assert begin_concentration.await_count == 1
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json()['damage'] == 0


async def test_self_target_keeps_its_reaction_and_original_cast_separate(client, db_session,
        shield_battle, combat_server_dice):
    _, caster, combat, headers, body, _ = shield_battle
    caster.derived = {**caster.derived, 'ac': 15}
    body['target_ids'] = [caster.id]
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url, confirm, waiting = await start(client, shield_battle)
    assert waiting['reaction_prompt'] and FRAME not in str(waiting)
    snapshot = (await client.get(url, headers=headers)).json()
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(caster, combat, snapshot['turn_states'][caster.id]['pending_attack_reaction']))
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    state = combat.turn_states[caster.id]
    assert state['action_used'] and state['reaction_used'] and state['war_magic_ready']
    assert not state.get('pending_spell') and not state.get(FRAME) and not state.get('pending_attack_reaction')
    assert caster.spell_slots == {'1st': 2}
    root = (await client.post(url + '/spell-confirm', headers=headers, json=confirm)).json()
    assert root['remaining_slots'] == {'1st': 2}


async def test_existing_shield_does_not_stack(client, db_session, shield_battle, combat_server_dice):
    _, _, combat, headers, _, ward = shield_battle
    ward.conditions = ['shield_spell']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url, _, waiting = await start(client, shield_battle)
    assert waiting['pending_defense']
    snapshot = (await client.get(url, headers=headers)).json()
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction']))
    assert done.status_code == 200 and done.json()['damage'] == 6, done.text
    assert done.json()['reaction_effect']['new_ac'] == 20


@pytest.mark.parametrize('target_kind', ['character', 'enemy'])
async def test_existing_shield_can_make_original_spell_miss_without_spending_another_slot(client, db_session,
        shield_battle, combat_server_dice, target_kind):
    session, _, _, headers, body, ward = shield_battle
    if target_kind == 'character':
        ward.conditions = ['shield_spell']
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(conditions=['shield_spell'], derived={'hp_max': 100, 'ac': 15})
        session.game_state = {**session.game_state, 'enemies': enemies}
        body.update(spell_name='火焰射线', target_ids=['target'])
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    _, _, result = await start(client, shield_battle)
    assert result['damage'] == 0 and not result.get('pending_defense')
    assert not result['dice_result']['attack']['hit'] and result['dice_result']['attack']['target_ac'] == 20
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 3}


@pytest.mark.parametrize('field', ['reaction_type', 'combat_id', 'pending_reaction_id', 'target_id'])
async def test_foreign_choice_cannot_change_paid_spell(client, db_session, shield_battle, combat_server_dice, field):
    _, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[10], damage=[3])
    url, _, _ = await start(client, shield_battle)
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    answer[field] = 'uncanny_dodge' if field == 'reaction_type' else str(uuid4())
    failed = await client.post(url + '/reaction', headers=headers, json=answer)
    assert failed.status_code == 409, failed.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots == {'1st': 3} and ward.hp_current == 100
    assert FRAME in combat.turn_states[caster.id]


async def test_removed_caster_cancels_without_sticking_or_spending_shield(client, db_session,
        shield_battle, combat_server_dice):
    _, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[10], damage=[3])
    url, _, _ = await start(client, shield_battle)
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    caster_id = caster.id
    await db_session.delete(caster)
    await db_session.commit()
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['cancelled'], done.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert not combat.turn_states[caster_id].get(FRAME) and not combat.turn_states[caster_id].get('pending_spell')
    assert ward.spell_slots == {'1st': 3} and ward.hp_current == 100


async def test_multiplayer_private_choice_transfers_and_original_receipt_uses_current_operator(client,
        db_session, shield_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, body, ward = shield_battle
    guest = User(id=str(uuid4()), username='spell-shield-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    url, confirm, waiting = await start(client, shield_battle)
    assert waiting['reaction_prompt'] is None
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert 'pending_spell' not in snapshot['turn_states'][caster.id] and FRAME not in str(snapshot)
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    set_character_control(session, caster, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert (await client.post(url + '/spell-confirm', headers=host, json=confirm)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=answer)
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    root = await client.post(url + '/spell-confirm', headers=guest_headers, json=confirm)
    assert root.status_code == 200 and not root.json()['pending_defense'] and root.json()['damage'] == 0, root.text
    assert (await client.post(url + '/reaction', headers=host, json=answer)).json() == done.json()
