"""Maneuvering Attack resumes an independent movement after another creature defends."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from models import Character
from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle, hit_to_movement  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(client, db, fixture, *, caster_kind='enemy', missile=True):
    session, combat, hero, carrier, headers, _, _ = fixture
    url, damage, movement, _ = await hit_to_movement(client, fixture)
    for item in (session, combat, hero, carrier):
        await db.refresh(item)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    ward = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Carried wizard',
        race='Human', char_class='Wizard', level=5, is_player=False, hp_current=100,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        derived={'hp_max': 100, 'ac': 15, 'base_speed': 30}, equipment={}, class_resources={},
        conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}},
        known_spells=['Shield'], spell_slots={'1st': 3})
    db.add(ward)
    name = '魔法飞弹' if missile else '火焰射线'
    marker = build_ready_spell_concentration_name(name)
    companions = [carrier.id, ward.id]
    if caster_kind == 'character':
        from services.dnd_rules import calc_derived
        source = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Prepared wizard',
            race='Human', char_class='Wizard', level=5, is_player=False, hp_current=100,
            ability_scores=deepcopy(ward.ability_scores), derived={**calc_derived('Wizard', 5, ward.ability_scores), 'hp_max': 100},
            known_spells=['Magic Missile'], cantrips=['Fire Bolt'], spell_slots={'1st': 2},
            conditions=[], concentration=marker, equipment={}, class_resources={})
        db.add(source)
        source_id = source.id
        companions.append(source_id)
    else:
        source_id = 'prepared-mage'
        source = {'id': source_id, 'name': 'Prepared mage', 'hp_current': 100, 'level': 5,
            'known_spells': [name], 'spell_slots': {'1st': 2}, 'conditions': [], 'concentration': marker,
            'derived': {'hp_max': 100, 'ac': 15, 'spell_attack_bonus': 6, 'spell_save_dc': 14}}
        session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], source]}
    session.game_state = {**session.game_state, 'companion_ids': companions}
    combat.turn_order = [*combat.turn_order, {'character_id': ward.id, 'name': ward.name},
        {'character_id': source_id, 'name': 'Prepared mage', 'is_enemy': caster_kind == 'enemy'}]
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 5, 'y': 7}, source_id: {'x': 1, 'y': 1}}
    ready = build_ready_spell_payload(actor_id=source_id, actor_name='Prepared mage', target_id=ward.id,
        target_name=ward.name, spell_name=name, spell_level=1 if missile else 0,
        slot_already_consumed=missile, slot_key='1st' if missile else None,
        slots_remaining=2 if missile else None)
    ready['character_level'] = 5
    combat.turn_states = {**combat.turn_states, source_id: {'ready_action': ready, 'action_used': True}}
    await db.commit()
    return url, damage, movement, ward, source_id


def answer(combat, defender, prompt, kind='shield'):
    return {'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id']}


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_maneuver_passenger_defense_keeps_paid_path_and_receipts(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, caster_kind, missile, kind):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, damage_body, move_body, ward, source = await prepare(client, db_session, maneuver_battle,
        caster_kind=caster_kind, missile=missile)
    combat.grid_data = {f'{x}_7': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'} for x in (3, 4)}
    await db_session.commit()
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    combat_server_dice(d20=[10], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move_body)
    assert waiting.status_code == 200, waiting.text
    stage = waiting.json()
    assert stage['pending_movement'] and not stage['reaction_resolved']
    assert stage['entity_positions'][carrier.id] == {'x': 4, 'y': 6}
    assert stage['reaction_effect']['cost_ft'] == 5 and stage['reaction_effect']['distance_ft'] == 5
    assert stage['reaction_effect']['budget_ft'] == 15
    assert PENDING_MOVE not in str(stage) and 'pending_ready_spell_hit' not in str(stage)
    assert (await client.post(url + '/reaction', headers=headers, json=move_body)).json() == stage
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 98
    saved = combat.turn_states[carrier.id]
    assert saved['movement_used'] == 25 and saved['reaction_used']
    assert saved[PENDING_MOVE]['kind'] == 'reaction'
    assert not saved.get('pending_maneuver_move')
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()['pending_movement']
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    reply = answer(combat, ward, prompt, kind)
    first, duplicate = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=reply) for _ in range(2)))
    assert first.status_code == duplicate.status_code == 200, (first.text, duplicate.text)
    assert first.json() == duplicate.json()
    result = first.json()
    assert not result['pending_movement']
    movement = result['reaction_movement_result']
    assert movement['path'] == move_body['maneuver_move_path']
    assert movement['cost_ft'] == 10 and movement['distance_ft'] == 10 and movement['budget_ft'] == 15
    assert len(movement['hazards']) == 2 and len(movement['ready_action_results']) == 1
    assert result['entity_positions'][ward.id] == {'x': 3, 'y': 7}
    replay = (await client.post(url + '/reaction', headers=headers, json=move_body)).json()
    assert not replay['pending_movement'] and replay['reaction_resolved']
    assert replay['reaction_effect'] == movement
    assert not (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()['pending_movement']
    await db_session.refresh(ward)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    expected = 0 if kind == 'shield' else 12 if missile else 6
    assert ward.hp_current == 96 - expected
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert PENDING_MOVE not in combat.turn_states[carrier.id]
    assert not combat.turn_states[source].get('pending_ready_spell_hit')


async def arm_passenger_ready_weapon(db, fixture, ward, source, *, hp=100):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, _, _, _, _, _ = fixture
    enemies = deepcopy(session.game_state['enemies'])
    enemy = next(entry for entry in enemies if entry['id'] == source)
    enemy.update(hp_current=hp, concentration=None, attack_bonus=6, damage_dice='1d8', damage_type='slashing',
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]})
    enemy['derived'] = {**enemy['derived'], 'attack_bonus': 6, 'str_mod': 3}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, source: {'x': 4, 'y': 8}}
    combat.turn_states = {**combat.turn_states, source: {'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=source, actor_name=enemy['name'],
            target_id=ward.id, target_name=ward.name)}}
    await db.commit()


@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_passenger_weapon_hit_updates_damage_in_saved_movement(client, db_session,
        maneuver_battle, combat_server_dice, kind):
    _, combat, _, carrier, headers, _, _ = maneuver_battle
    url, _, move, ward, source = await prepare(client, db_session, maneuver_battle)
    await arm_passenger_ready_weapon(db_session, maneuver_battle, ward, source)
    combat_server_dice(d20=[11], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    done = await client.post(url + '/reaction', headers=headers,
        json=answer(combat, ward, waiting.json()['reaction_prompt'], kind))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    attack = done.json()['reaction_movement_result']['ready_action_results'][0]
    await db_session.refresh(ward)
    await db_session.refresh(carrier)
    assert attack['target_new_hp'] == ward.hp_current
    assert attack['target_state']['target_id'] == ward.id
    assert (ward.hp_current == 100) == (kind == 'shield') and carrier.hp_current == 30


@pytest.mark.parametrize('lethal', [False, True])
async def test_passenger_riposte_restores_carrier_route(client, db_session, maneuver_battle,
        combat_server_dice, lethal):
    from services.dnd_rules import calc_derived
    session, combat, _, carrier, headers, _, _ = maneuver_battle
    url, _, move, ward, source = await prepare(client, db_session, maneuver_battle)
    await arm_passenger_ready_weapon(db_session, maneuver_battle, ward, source, hp=1 if lethal else 100)
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Battle Master', 3
    ward.ability_scores = {**ward.ability_scores, 'str': 16}
    ward.derived = {**calc_derived('Fighter', 3, ward.ability_scores, 'Battle Master'), 'hp_max': 100}
    ward.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    ward.class_resources = {'superiority_dice_remaining': 2, 'maneuvers_known': ['riposte']}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'melee_attack_missed'
    combat_server_dice(d20=[18], damage=[3])
    reply = answer(combat, ward, prompt, 'riposte')
    done = await client.post(url + '/reaction', headers=headers, json=reply)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json()['reaction_movement_result']['distance_ft'] == 10
    assert (await client.post(url + '/reaction', headers=headers, json=reply)).json() == done.json()
    await db_session.refresh(ward)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = next(entry for entry in session.game_state['enemies'] if entry['id'] == source)
    assert (enemy['hp_current'] == 0) == lethal
    assert ward.hp_current == 100 and ward.class_resources['superiority_dice_remaining'] == 1
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert PENDING_MOVE not in combat.turn_states[carrier.id]
    assert not combat.turn_states[source].get('pending_ready_spell_hit')


@pytest.mark.parametrize('stage', ['start', 'choice'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_maneuver_defense_commit_recovery(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, stage, after_commit):
    _, combat, _, carrier, headers, _, _ = maneuver_battle
    url, damage, move, ward, _ = await prepare(client, db_session, maneuver_battle)
    combat_server_dice(damage=[3])
    body = move
    if stage == 'choice':
        waiting = await client.post(url + '/reaction', headers=headers, json=move)
        assert waiting.status_code == 200, waiting.text
        body = answer(combat, ward, waiting.json()['reaction_prompt'], 'decline')
    from services import state_revision_service, combat_maneuvering_service, combat_reaction_move_continuation_service
    module = combat_maneuvering_service if stage == 'start' else combat_reaction_move_continuation_service
    commit = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('reaction movement commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='reaction movement commit fault'):
        await client.post(url + '/reaction', headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    restored = await client.post(url + '/reaction', headers=headers, json=body)
    assert restored.status_code == 200, restored.text
    if stage == 'start':
        restored = await client.post(url + '/reaction', headers=headers,
            json=answer(combat, ward, restored.json()['reaction_prompt'], 'decline'))
    assert restored.status_code == 200 and not restored.json()['pending_movement'], restored.text
    assert not (await client.post(url + '/damage-roll', headers=headers, json=damage)).json()['pending_movement']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 88 and combat.turn_states[carrier.id]['movement_used'] == 25


async def add_opportunity_enemy(db, fixture):
    session, combat, _, _, _, _, _ = fixture
    enemy = {'id': 'opportunity-foe', 'name': 'Passage guard', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 15, 'attack_bonus': 6, 'str_mod': 3},
        'attack_bonus': 6, 'damage_dice': '1d8', 'damage_type': 'slashing', 'conditions': [],
        'equipment': {'weapons': [{'name': 'Longsword', 'equipped': True}]}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.turn_order = [*combat.turn_order, {'character_id': enemy['id'], 'name': enemy['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 6, 'y': 7}}
    await db.commit()
    return enemy


@pytest.mark.parametrize('kind', ['protection', 'decline'])
async def test_protection_before_departure_then_passenger_shield(client, db_session, maneuver_battle,
        combat_server_dice, kind):
    from services.dnd_rules import calc_derived
    _, combat, guard, carrier, headers, _, _ = maneuver_battle
    url, damage, move, ward, _ = await prepare(client, db_session, maneuver_battle)
    await add_opportunity_enemy(db_session, maneuver_battle)
    guard.fighting_style = 'Protection'
    guard.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
    guard.derived = calc_derived('Fighter', 10, guard.ability_scores, 'Battle Master', fighting_style='Protection')
    combat.turn_states = {**combat.turn_states, guard.id: {**combat.turn_states[guard.id], 'reaction_used': False}}
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'ally_attack_declared' and prompt['protected_id'] == carrier.id
    assert waiting.json()['entity_positions'][carrier.id] == {'x': 5, 'y': 6}
    assert waiting.json()['reaction_effect']['cost_ft'] == 0
    guard_body = answer(combat, guard, prompt, kind)
    protected = await client.post(url + '/reaction', headers=headers, json=guard_body)
    assert protected.status_code == 200 and protected.json()['pending_movement'], protected.text
    assert protected.json()['dice_roll']['result'] == (1 if kind == 'protection' else 18)
    assert protected.json()['dice_roll']['count'] == (2 if kind == 'protection' else 1)
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    done = await client.post(url + '/reaction', headers=headers, json=answer(combat, ward, prompt))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    movement = done.json()['reaction_movement_result']
    assert len(movement['opportunity_results']) == 1 and movement['distance_ft'] == 10
    assert len(movement['ready_action_results']) == 1
    await db_session.refresh(carrier)
    await db_session.refresh(ward)
    assert (carrier.hp_current == 30) == (kind == 'protection')
    assert ward.hp_current == 100
    replay = (await client.post(url + '/reaction', headers=headers, json=guard_body)).json()
    assert not replay['pending_movement'] and replay['reaction_movement_result'] == movement
    assert not (await client.post(url + '/damage-roll', headers=headers, json=damage)).json()['pending_movement']


async def test_opportunity_concentration_save_resumes_without_second_attack(client, db_session,
        maneuver_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    session, combat, _, carrier, headers, _, _ = maneuver_battle
    url, _, move, _, source = await prepare(client, db_session, maneuver_battle)
    await add_opportunity_enemy(db_session, maneuver_battle)
    carrier.level, carrier.subclass, carrier.concentration = 9, 'Champion', 'Bless'
    carrier.derived = {**calc_derived('Fighter', 9, carrier.ability_scores, 'Champion'), 'base_speed': 60, 'hp_max': 30}
    carrier.class_resources = {'indomitable_remaining': 1}
    from services.character_control_service import set_character_control
    set_character_control(session, carrier, user_id=session.user_id)
    combat.turn_states = {**combat.turn_states, source: {}}
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['reactor_character_id'] == carrier.id
    await db_session.refresh(carrier)
    wounded = carrier.hp_current
    combat_server_dice(d20=[20], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=answer(combat, carrier, prompt, 'indomitable'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    movement = done.json()['reaction_movement_result']
    assert len(movement['opportunity_results']) == 1 and movement['distance_ft'] == 10
    assert movement['opportunity_results'][0]['result']['incoming_attack']['concentration_check']['success']
    await db_session.refresh(carrier)
    assert carrier.hp_current == wounded and carrier.concentration == 'Bless'
    assert carrier.class_resources['indomitable_remaining'] == 0


async def test_two_passengers_pause_same_step_without_repeating_hazard(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, _, move, ward, source = await prepare(client, db_session, maneuver_battle)
    other = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Second carried wizard',
        race='Human', char_class='Wizard', level=5, is_player=False, hp_current=100,
        ability_scores=deepcopy(ward.ability_scores), derived=deepcopy(ward.derived), equipment={}, class_resources={},
        conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}},
        known_spells=['Shield'], spell_slots={'1st': 3})
    db_session.add(other)
    mage = deepcopy(next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == source))
    mage.update(id='second-mage', name='Second mage')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], mage],
        'companion_ids': [carrier.id, ward.id, other.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name},
        {'character_id': mage['id'], 'name': mage['name'], 'is_enemy': True}]
    # Two free hands and two different offsets; the hero is moved after its
    # already resolved attack so it does not occupy the second passenger's path.
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 8, 'y': 5},
        other.id: {'x': 5, 'y': 5}, mage['id']: {'x': 1, 'y': 2}}
    ready = deepcopy(combat.turn_states[source]['ready_action'])
    ready.update(actor_id=mage['id'], target_id=other.id, target_name=other.name)
    combat.turn_states = {**combat.turn_states, mage['id']: {'ready_action': ready, 'action_used': True}}
    combat.grid_data = {'4_7': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'}}
    await db_session.commit()
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    combat_server_dice(damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    for defender in (ward, other):
        assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][defender.id]['pending_attack_reaction']
        waiting = await client.post(url + '/reaction', headers=headers, json=answer(combat, defender, prompt, 'decline'))
    assert waiting.status_code == 200 and not waiting.json()['pending_movement'], waiting.text
    movement = waiting.json()['reaction_movement_result']
    assert len(movement['ready_action_results']) == 2 and len(movement['hazards']) == 1
    await db_session.refresh(ward)
    await db_session.refresh(other)
    assert ward.hp_current == 86 and other.hp_current == 88


async def test_last_enemy_cleanup_waits_for_passenger_defense(client, db_session, maneuver_battle, combat_server_dice):
    session, _, _, _, headers, _, _ = maneuver_battle
    enemy = {**session.game_state['enemies'][0], 'hp_current': 1}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    url, damage, move, ward, _ = await prepare(client, db_session, maneuver_battle, caster_kind='character')
    _, combat, _, _, _, _, _ = maneuver_battle
    combat_server_dice(damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'] and not waiting.json()['combat_over'], waiting.text
    reply = answer(combat, ward, waiting.json()['reaction_prompt'])
    done = await client.post(url + '/reaction', headers=headers, json=reply)
    assert done.status_code == 200 and done.json()['combat_over'] and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=reply)).json() == done.json()
    assert (await client.post(url + '/reaction', headers=headers, json=move)).json()['combat_over']
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage)).json()['combat_over']


@pytest.mark.parametrize('handoff', [False, True])
async def test_guest_passenger_choice_is_private_and_follows_control(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, carrier, host, _, _ = maneuver_battle
    url, damage, move, ward, _ = await prepare(client, db_session, maneuver_battle)
    guest = User(id=str(uuid4()), username='reaction-passenger', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(damage=[3])
    waiting = await client.post(url + '/reaction', headers=host, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert 'pending_attack_reaction' not in str(waiting.json())
    assert waiting.json().get('reaction_prompt') is None
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert PENDING_MOVE not in str(snapshot) and 'pending_ready_spell_hit' not in str(snapshot)
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    reply = answer(combat, ward, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=reply)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest_headers, json=move)).status_code == 403
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=damage)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(PENDING_MOVE not in str(data) and 'pending_ready_spell_hit' not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == hero.user_id)
    operator = guest_headers
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_headers, json=reply)).status_code == 403
        operator = host
    done = await client.post(url + '/reaction', headers=operator, json=reply)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=operator, json=reply)).json() == done.json()
    root = (await client.post(url + '/reaction', headers=host, json=move)).json()
    assert not root['pending_movement'] and root['entity_positions'][carrier.id] == {'x': 3, 'y': 6}


@pytest.mark.parametrize('mode', ['evasive', 'speed_reduced', 'incapacitated', 'displaced'])
async def test_resumption_preserves_paid_die_and_rechecks_route(client, db_session, maneuver_battle,
        combat_server_dice, mode):
    _, combat, _, carrier, headers, _, _ = maneuver_battle
    url, _, move, ward, _ = await prepare(client, db_session, maneuver_battle)
    if mode == 'evasive':
        carrier.level, carrier.subclass = 3, 'Battle Master'
        carrier.class_resources = {'maneuvers_known': ['evasive'], 'superiority_dice_remaining': 2}
        move['evasive_footwork'] = True
    await db_session.commit()
    combat_server_dice(damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(carrier)
    await db_session.refresh(combat)
    if mode == 'evasive':
        assert carrier.class_resources['superiority_dice_remaining'] == 1
        assert waiting.json()['reaction_effect']['evasive_footwork']['total'] == 3
        assert not waiting.json()['reaction_effect']['evasive_footwork']['ended']
    if mode == 'speed_reduced':
        carrier.derived = {**carrier.derived, 'base_speed': 20}
    if mode == 'incapacitated':
        carrier.hp_current, carrier.conditions = 0, ['unconscious']
    if mode == 'displaced':
        combat.entity_positions = {**combat.entity_positions, carrier.id: {'x': 9, 'y': 9}}
    await db_session.commit()
    done = await client.post(url + '/reaction', headers=headers,
        json=answer(combat, ward, waiting.json()['reaction_prompt']))
    if mode == 'displaced':
        assert done.status_code == 409, done.text
        await db_session.refresh(ward)
        assert ward.spell_slots == {'1st': 3}
        return
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    movement = done.json()['reaction_movement_result']
    if mode == 'evasive':
        assert movement['evasive_footwork']['total'] == 3 and movement['evasive_footwork']['ended']
        assert movement['distance_ft'] == 10
        await db_session.refresh(carrier)
        assert carrier.class_resources['superiority_dice_remaining'] == 1
    else:
        assert movement['distance_ft'] == 5 and movement['stop_reason'] == mode
    await db_session.refresh(combat)
    assert combat.turn_states[carrier.id]['movement_used'] == 25
