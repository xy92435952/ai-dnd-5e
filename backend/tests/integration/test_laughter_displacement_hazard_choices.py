"""Paid pushes and reaction moves resume after a terrain-triggered Laughter save."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_laughter_single_spell_damage_choices import view
from tests.integration.test_mending_targets import companion
from tests.integration.test_pushing_indomitable_hazards import prepare_hit, pushing_battle  # noqa: F401
from tests.integration.test_reaction_move_indomitable_hazards import add_passenger, prepare_root
from tests.integration.test_slow_ai_spell_delay import turn
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration
LAUGHTER = 'Hideous Laughter'


async def assign_defender(db, session, hero, defender):
    guest = User(id=str(uuid4()), username='displacement-defender', password_hash='test-only')
    db.add(guest)
    await db.flush()
    session.is_multiplayer, session.host_user_id, session.room_code = True, hero.user_id, 'L502'
    defender.user_id, defender.is_player = guest.id, True
    set_character_control(session, defender, user_id=guest.id)
    db.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=defender.id, role='player')])
    return {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}


async def cast_laughter(client, db, session, combat, hero, defender, host, dice, *, caster=None, position=None):
    turn_index = combat.current_turn_index
    if caster is None:
        caster = await companion(db, session, hero)
        caster.char_class, caster.level = 'Wizard', 5
        caster.ability_scores = {**caster.ability_scores, 'int': 18}
        caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
        caster.known_spells = caster.prepared_spells = [LAUGHTER]
        caster.spell_slots, caster.equipment = {'1st': 1}, {'gear': ['Component Pouch']}
        combat.turn_order = [*combat.turn_order, {'character_id': caster.id, 'name': caster.name}]
        combat.current_turn_index = len(combat.turn_order) - 1
        combat.entity_positions = {**combat.entity_positions, caster.id: position or {'x': 2, 'y': 8}}
        session.game_state = {**session.game_state,
            'companion_ids': [*session.game_state.get('companion_ids', []), caster.id]}
        set_character_control(session, caster, user_id=hero.user_id)
    defender.ability_scores = {**defender.ability_scores, 'int': 10, 'wis': 10}
    defender.proficient_saves = []
    defender.derived = {**defender.derived, 'saving_throws': {'wis': 0}}
    defender.class_resources = {**defender.class_resources, 'indomitable_remaining': 0}
    await db.commit()
    dice(d20=[2])
    await post(client, session, host, 'spell', {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'spell_name': LAUGHTER, 'spell_level': 1, 'target_ids': [defender.id]})
    for row in (session, combat, defender):
        await db.refresh(row)
    assert {'prone', 'incapacitated'} <= set(defender.conditions)
    combat.current_turn_index = turn_index
    combat.turn_states = {**combat.turn_states, caster.id: {}}
    return caster


async def choose(client, session, combat, defender, host, owner, key, kind):
    assert key not in (await view(client, session, host))['turn_states'].get(defender.id, {})
    board = await view(client, session, owner)
    assert 'hazard_control_checkpoint' not in str(board) and 'hazard_parent' not in str(board)
    prompt = board['turn_states'][defender.id][key]
    assert 'continuation' not in prompt
    return {'combat_id': combat.id, 'character_id': defender.id, 'target_id': defender.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': kind}, prompt


@pytest.mark.parametrize('first_save', ['success', 'fail'])
async def test_weapon_repeat_save_precedes_displacement_and_terrain(
        client, db_session, pushing_battle, combat_server_dice, monkeypatch, first_save):
    session, combat, hero, ward, host, _, _ = pushing_battle
    owner = await assign_defender(db_session, session, hero, ward)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    caster = await cast_laughter(client, db_session, session, combat, hero, ward, host, combat_server_dice)
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    body = await prepare_hit(client, pushing_battle, combat_server_dice, owner)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    ward.class_resources = {**ward.class_resources,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    await db_session.commit()
    rolls = [12, 8, 20] if first_save == 'success' else [6, 4, 20, 12, 8]
    combat_server_dice(d20=rolls, damage=[5])
    dice = dice_spy(monkeypatch)
    opening = await post(client, session, host, 'damage-roll', body)
    assert opening['pending_after_damage'] and opening['pending_movement'] and opening['reaction_prompt'] is None
    assert opening['maneuver_effect']['distance_ft'] == 0
    assert await post(client, session, host, 'damage-roll', body) == opening
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.entity_positions[ward.id] == {'x': 5, 'y': 6}
    assert ward.hp_current == 100 - opening['total_damage']
    first, original = await choose(client, session, combat, ward, host, owner, BARDIC,
        'bardic_spell_save' if first_save == 'success' else 'decline')
    assert original['applied_damage'] == opening['total_damage']
    await post(client, session, host, 'reaction', first, status=403)
    await post(client, session, owner, 'reaction', {**first, 'target_id': hero.id}, status=409)
    answer = await post(client, session, owner, 'reaction', first)
    if first_save == 'fail':
        assert answer['pending_after_damage'] and answer['maneuver_effect']['distance_ft'] == 0
        second, _ = await choose(client, session, combat, ward, host, owner, INDOMITABLE, 'decline')
        answer = await post(client, session, owner, 'reaction', second)
        assert answer['pending_after_damage'] and answer['pending_pushing']
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        assert combat.entity_positions[ward.id] == {'x': 5, 'y': 7}
        assert ward.hp_current == 100 - opening['total_damage'] - 2
        third, terrain = await choose(client, session, combat, ward, host, owner, BARDIC, 'bardic_spell_save')
        assert terrain['applied_damage'] == 2 and first['pending_reaction_id'] != third['pending_reaction_id']
        answer = await post(client, session, owner, 'reaction', third)
        assert answer['reaction_effect']['save']['bardic_inspiration']['roll'] == 5
        assert not (await post(client, session, owner, 'reaction', first))['pending_after_damage']
    assert not answer['pending_movement'] and not answer['pending_after_damage']
    final = await post(client, session, host, 'damage-roll', body)
    assert final == await post(client, session, host, 'damage-roll', body)
    assert final['damage_roll'] == opening['damage_roll'] and final['total_damage'] == opening['total_damage']
    assert final['target_state']['position'] == {'x': 5, 'y': 9}
    hazard, = final['maneuver_effect']['hazards']
    assert hazard['final_damage'] == 2 and hazard['saving_throw']['d20'] == 20
    if first_save == 'fail':
        assert hazard['condition_damage_save']['ended']
    await db_session.refresh(ward)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - opening['total_damage'] - 2
    assert {'prone', 'incapacitated'} & set(ward.conditions) == {'prone'}
    assert get_turn_state(combat, ward.id)['movement_used'] == 3
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert [call.args[1] for call in dice.call_args_list].count(20) == len(rolls)


@pytest.mark.parametrize('root_kind', ['maneuver', 'ready'])
async def test_reaction_move_dragged_passenger_resumes_paid_parent(
        client, db_session, maneuver_battle, combat_server_dice, monkeypatch, root_kind):
    session, combat, hero, carrier, host, _, _ = maneuver_battle
    passenger = await add_passenger(db_session, maneuver_battle)
    owner = await assign_defender(db_session, session, hero, passenger)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    caster = await cast_laughter(client, db_session, session, combat, hero, passenger, host, combat_server_dice)
    await db_session.commit()
    combat_server_dice(d20=[16], damage=[3, 3])
    url, route, body, damage_body = await prepare_root(client, db_session, maneuver_battle, root_kind)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    combat.grid_data = {'4_7': {'type': 'hazard', 'label': 'Fire jet', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    passenger.class_resources = {**passenger.class_resources,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[5, 4])
    dice = dice_spy(monkeypatch)
    start = await post_with_ready_release(client, url, route, headers=host, json=body)
    assert start.status_code == 200, start.text
    opening = start.json()
    assert opening['pending_after_damage'] and opening['pending_movement'] and opening['reaction_prompt'] is None
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert passenger.hp_current == 55
    assert combat.entity_positions[passenger.id] == {'x': 4, 'y': 7}
    assert get_turn_state(combat, carrier.id)['reaction_used'] and movement_frame(combat, carrier.id)
    first, _ = await choose(client, session, combat, passenger, host, owner, BARDIC, 'bardic_spell_save')
    await post(client, session, host, 'reaction', first, status=403)
    if root_kind == 'maneuver':
        commit = AsyncSession.commit

        async def lose_response(db):
            await commit(db)
            raise RuntimeError('passenger save response lost')

        with monkeypatch.context() as fault:
            fault.setattr(AsyncSession, 'commit', lose_response)
            with pytest.raises(RuntimeError, match='passenger save response lost'):
                await post(client, session, owner, 'reaction', first)
    answer = await post(client, session, owner, 'reaction', first)
    assert answer == await post(client, session, owner, 'reaction', first)
    assert not answer['pending_after_damage'] and not answer['pending_movement']
    root = await post(client, session, host, route.removeprefix('/'), body)
    assert not root.get('pending_after_damage') and not root['pending_movement']
    if root_kind == 'maneuver':
        move = root['reaction_effect']
        assert not (await post(client, session, host, 'damage-roll', damage_body))['pending_movement']
    else:
        move, = [entry for entry in root['ready_action_results'] if entry['actor_id'] == carrier.id]
    hazard, = move['hazards']
    assert hazard['final_damage'] == 5
    assert hazard['condition_damage_save']['ended']
    save = answer['reaction_effect']['save']
    assert save['d20'] == save['other_roll'] == 12 and save['bardic_inspiration']['roll'] == 4
    assert move['cost_ft'] == 10
    await db_session.refresh(combat)
    assert combat.entity_positions[carrier.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[passenger.id] == {'x': 3, 'y': 7}
    assert not get_turn_state(combat, passenger.id).get('reaction_used')
    faces = [call.args[1] for call in dice.call_args_list]
    assert faces == ([20] if root_kind == 'ready' else []) + [6, 20, 20, 6]


async def test_thunderwave_retains_spell_and_terrain_saves(client, db_session, push_battle, combat_server_dice, monkeypatch):
    session, caster, combat, host, body, ward = push_battle
    owner = await assign_defender(db_session, session, caster, ward)
    caster.known_spells = caster.prepared_spells = [LAUGHTER, '雷鸣波']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    ward.derived = {**ward.derived, 'immunities': ['thunder']}
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await cast_laughter(client, db_session, session, combat, caster, ward, host, combat_server_dice, caster=caster)
    ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    command = {**body, **turn(combat), 'request_id': str(uuid4())}
    combat_server_dice(d20=[1, 20, 20, 6, 4, 19], damage=[4, 4, 5])
    dice = dice_spy(monkeypatch)
    waiting = await post(client, session, host, 'spell', command)
    assert waiting['pending_save'] and not waiting.get('pending_after_damage')
    first, _ = await choose(client, session, combat, ward, host, owner, INDOMITABLE, 'decline')
    entered = await post(client, session, owner, 'reaction', first)
    assert entered['pending_after_damage'] and entered['pending_movement']
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 5} and ward.hp_current == 98
    second, terrain = await choose(client, session, combat, ward, host, owner, INDOMITABLE, 'indomitable')
    assert terrain['applied_damage'] == 2
    final = await post(client, session, owner, 'reaction', second)
    assert final == await post(client, session, owner, 'reaction', second)
    assert not final.get('pending_after_damage') and not final.get('pending_movement')
    root = await post(client, session, host, 'spell', command)
    target = next(row for row in root['target_results'] if row['target_id'] == ward.id)
    assert target['damage'] == 0 and target['hp_current'] == 98
    assert target['forced_movement']['distance_ft'] == 10
    hazard, = target['forced_movement']['hazards']
    assert hazard['saving_throw']['ability'] == 'dex' and hazard['saving_throw']['d20'] == 20
    assert hazard['condition_damage_save']['save']['ability'] == 'wis'
    assert hazard['condition_damage_save']['save']['indomitable']['rolled_result'] == 19
    logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
    assert sum((row.dice_result or {}).get('type') == 'condition_damage_save' for row in logs) == 1
    assert [call.args[1] for call in dice.call_args_list].count(8) == 2
    assert [call.args[1] for call in dice.call_args_list].count(6) == 1
