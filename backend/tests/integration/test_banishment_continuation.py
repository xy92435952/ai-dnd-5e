"""World lifecycle kernel after an explicit, server-side combat handoff.

The production combat-exit integration remains separately gated. These fixtures
call the trusted handoff directly, then exercise real DB/HTTP world commands.
"""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.banishment_continuation_service import (
    LEDGER, records, handoff_banishments, advance_world_banishments,
)
from services.combat_banishment_service import LEDGER_KEY, advance_banishments, finish_combat_banishments
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick, enter_combat_clock, leave_combat_clock, advance_clock_interval
from services.condition_time_service import advance_world_condition_time
from tests.integration.test_banishment_world_presence import setup as begin
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def stage(db, battle, *, native='material', character=False, final=0, remove_enemies=False):
    session, hero, combat, _ = battle
    source, target = await begin(db, battle, native=native, character=character)
    enter_combat_clock(session, combat)
    combat.turn_states = {hero.id: {'action_used': True}} if final else {}
    await leave_combat_clock(db, session, combat)
    assert world_tick(session) == final
    moved = await handoff_banishments(db, session, combat, final_round_elapsed=final)
    assert len(moved) == 1
    assert await handoff_banishments(db, session, combat, final_round_elapsed=final) == []
    await db.delete(combat)
    session.combat_active = False
    if remove_enemies:
        session.game_state = {**session.game_state, 'enemies': []}
        flag_modified(session, 'game_state')
    await db.commit()
    return moved[0], source, target


async def tick(db, session, rounds=1):
    for _ in range(rounds):
        timing = await advance_clock_interval(db, session, f'world-test:{world_tick(session)}')
        await advance_world_condition_time(db, session, elapsed_rounds=timing['elapsed_rounds'])


async def snapshot(db, session, hero):
    await db.refresh(session)
    await db.refresh(hero)
    return deepcopy((session.game_state, hero.conditions, hero.condition_durations,
        hero.class_resources, hero.concentration, hero.hp_current, hero.spell_slots))


@pytest.mark.parametrize('native', ['material', 'astral'])
@pytest.mark.parametrize('character', [False, True])
@pytest.mark.parametrize('final', [0, 1])
async def test_deleted_combat_lifetime_reload_and_no_double_tick(
        client, db_session, fighter_battle, native, character, final):
    session, hero, _, headers = fighter_battle
    key, source, target = await stage(db_session, fighter_battle, native=native, character=character,
        final=final, remove_enemies=True)
    row = records(session)['casts'][key]
    assert row['clock']['remaining_rounds'] == 10 - final
    assert row['phase'] == 'active'
    before = await snapshot(db_session, session, hero)
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public.status_code == 200, public.text
    assert LEDGER not in public.text and 'world_record_id' not in public.text
    assert await snapshot(db_session, session, hero) == before
    await tick(db_session, session, 9 - final)
    await db_session.commit()
    await db_session.refresh(session)
    assert records(session)['casts'][key]['clock']['remaining_rounds'] == 1
    assert not await advance_world_banishments(db_session, session)
    assert records(session)['casts'][key]['clock']['remaining_rounds'] == 1
    await tick(db_session, session)
    await db_session.commit()
    state = records(session)['casts'][key]
    assert state['phase'] == 'finished'
    assert state['cast']['targets'][target]['status'] == ('departed' if native == 'astral' else 'returned')
    assert state['cast']['targets'][target]['full_duration'] is True
    assert world_tick(session) == 10
    after = await snapshot(db_session, session, hero)
    assert await advance_world_banishments(db_session, session) == []
    await db_session.commit()
    assert await snapshot(db_session, session, hero) == after
    assert not session.game_state['enemies']  # Saved NPCs are not new combatants.


@pytest.mark.parametrize('character', [False, True])
async def test_early_end_and_replaced_same_name_source_keep_original_return(
        db_session, fighter_battle, character):
    from services.concentration_identity_service import record_concentration_transition, INSTANCE_KEY
    session, hero, _, _ = fighter_battle
    key, source, target = await stage(db_session, fighter_battle, native='astral', character=character)
    caster = session.game_state['enemies'][0] if character else hero
    record_concentration_transition(caster, 'Banishment')
    resources = caster['class_resources'] if character else caster.class_resources
    newer = deepcopy(resources[INSTANCE_KEY])
    if character:
        flag_modified(session, 'game_state')
    await tick(db_session, session)
    saved = records(session)['casts'][key]['cast']['targets'][target]
    assert saved['status'] == 'returned' and saved['full_duration'] is False
    resources = caster['class_resources'] if character else caster.class_resources
    assert resources[INSTANCE_KEY] == newer


@pytest.mark.parametrize('reason', ['replacement', 'incapacitated', 'zero_hp'])
async def test_world_source_loss_returns_target_without_combat(db_session, fighter_battle, reason):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, native='astral')
    if reason == 'replacement':
        await set_concentration_with_cleanup(db_session, session, hero, 'Bless')
    else:
        if reason == 'incapacitated':
            hero.conditions = ['stunned']
        else:
            hero.hp_current = 0
        await advance_world_banishments(db_session, session)
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'returned'
    assert hero.concentration == ('Bless' if reason == 'replacement' else None)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_rest_original_request_recovers_world_expiry_once(
        client, db_session, fighter_battle, monkeypatch, after_commit):
    from services import rest_service
    session, hero, _, headers = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, native='astral')
    original = rest_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('world banishment rest interrupted')
    monkeypatch.setattr(rest_service, 'commit_revisioned', fault)
    url = f'/game/sessions/{session.id}/rest?rest_type=short'
    body = {'request_id': str(uuid4())}
    with pytest.raises(RuntimeError, match='world banishment rest interrupted'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(rest_service, 'commit_revisioned', original)
    await db_session.refresh(session)
    assert world_tick(session) == (600 if after_commit else 0)
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(session)
    # A short rest can maintain concentration until the spell's actual expiry.
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'departed'
    assert world_tick(session) == 600


async def test_return_to_original_place_after_party_travel(db_session, fighter_battle):
    from services.banishment_world_service import public_presence
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, character=True, remove_enemies=True)
    session.game_state = {**session.game_state, 'current_plane': 'Feywild',
        'location_graph': {'current_location_id': 'tower'}}
    session.current_scene = 'Tower'
    await tick(db_session, session, 10)
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'returned'
    assert hero.class_resources['current_location_id'] == 'mine'
    assert hero.class_resources['current_plane'] == 'material'
    assert public_presence(hero, session)['status'] == 'elsewhere'


@pytest.mark.parametrize('blocking', ['full', 'unknown', 'hazard'])
async def test_unresolved_placement_keeps_durable_reason_and_never_matures_on_retry(
        db_session, fighter_battle, blocking):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, native='astral')
    ledger = deepcopy(session.game_state[LEDGER])
    arena = ledger['casts'][key]['arena']
    if blocking == 'full':
        arena['positions'] = {f'occupant-{x}-{y}': {'x': x, 'y': y} for y in range(12) for x in range(20)}
    elif blocking == 'unknown':
        arena['valid'] = False
    else:
        arena['grid_data']['6_5'] = 'hazard'
    session.game_state = {**session.game_state, LEDGER: ledger}
    await set_concentration_with_cleanup(db_session, session, hero, None)
    row = records(session)['casts'][key]
    assert row['phase'] == 'return_pending'
    assert row['cast']['targets'][target]['world_return_reason'] == {
        'full': 'no_space', 'unknown': 'unknown_geometry', 'hazard': 'return_consequences'}[blocking]
    assert row['cast']['targets'][target]['full_duration'] is False
    await db_session.commit()
    await db_session.refresh(session)
    await tick(db_session, session, 12)
    assert records(session)['casts'][key]['phase'] == 'return_pending'
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena'] = {'valid': True, 'width': 20, 'height': 12, 'positions': {}, 'grid_data': {}}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await advance_world_banishments(db_session, session)
    final = records(session)['casts'][key]['cast']['targets'][target]
    assert final['status'] == 'returned' and final['full_duration'] is False


async def test_unknown_movement_invalidates_saved_geometry_without_rewriting_origin(db_session, fighter_battle):
    from services.gameplay_domain import invalidate_physical_scene
    session, _, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle)
    before = deepcopy(records(session)['casts'][key]['cast']['targets'][target]['origin'])
    invalidate_physical_scene(session)
    row = records(session)['casts'][key]
    assert not row['arena']['valid']
    assert row['cast']['targets'][target]['origin'] == before


async def test_handoff_and_legacy_combat_retries_have_one_owner(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    await begin(db_session, fighter_battle)
    enter_combat_clock(session, combat)
    moved = await handoff_banishments(db_session, session, combat, final_round_elapsed=0)
    before = deepcopy((session.game_state, hero.class_resources, combat.grid_data))
    assert await advance_banishments(db_session, session=session, combat=combat) == []
    assert await finish_combat_banishments(db_session, session=session, combat=combat)
    assert (session.game_state, hero.class_resources, combat.grid_data) == before
    assert combat.grid_data[LEDGER_KEY]['casts']['world-presence']['world_record_id'] == moved[0]
    await db_session.flush()
    await db_session.rollback()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert LEDGER not in session.game_state
    assert 'world_record_id' not in combat.grid_data[LEDGER_KEY]['casts']['world-presence']


async def test_missing_party_target_blocks_without_discarding_record(db_session, fighter_battle):
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, character=True)
    session.player_character_id = None
    session.game_state = {**session.game_state, 'companion_ids': []}
    await db_session.commit()
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        await advance_world_banishments(db_session, session, end_caster_id='target')
    assert error.value.status_code == 409
    assert session.game_state == before
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'active'


async def test_offboard_world_npc_death_ends_original_source(db_session, fighter_battle):
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, character=True, remove_enemies=True)
    state = read_gameplay_state(session)
    state.world.entities['sentinel'].state.update(hp_current=0, dead=True, life_state='dead')
    write_gameplay_state(session, state)
    await advance_world_banishments(db_session, session)
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'returned'
    assert records(session)['actors']['target']['actor']['concentration'] is None
    assert hero.hp_current > 0 and not session.game_state['enemies']


async def test_other_scene_combat_wrap_and_final_partial_round_age_world_source_once(db_session, fighter_battle):
    from models import CombatState
    from services.long_casting_clock_service import advance_combat_clock
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, remove_enemies=True)
    session.current_scene = 'Tower'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'tower'}}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': hero.id}], turn_states={}, grid_data={}, entity_positions={hero.id: {'x': 1, 'y': 1}})
    db_session.add(combat)
    await db_session.flush()
    session.combat_active = True
    enter_combat_clock(session, combat)
    for previous in range(1, 10):
        combat.round_number = previous + 1
        await advance_combat_clock(db_session, session, combat, previous_round=previous)
        await advance_combat_clock(db_session, session, combat, previous_round=previous)
    assert records(session)['casts'][key]['clock']['remaining_rounds'] == 1
    combat.turn_states = {hero.id: {'action_used': True}}
    await leave_combat_clock(db_session, session, combat)
    assert world_tick(session) == 10
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'returned'
    before = deepcopy(session.game_state)
    await leave_combat_clock(db_session, session, combat)
    assert session.game_state == before


async def test_physical_scene_uses_actual_occupied_cells_and_bounds(db_session, fighter_battle):
    from schemas.physical_damage import PhysicalScene
    session, hero, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle)
    state = read_gameplay_state(session)
    state.world.physical_scene = PhysicalScene(scene='Mine entrance', location_id='mine', plane='material',
        width=8, height=7, positions={hero.id: {'x': 6, 'y': 5}}, grid_data={'5_4': 'wall'})
    write_gameplay_state(session, state)
    await tick(db_session, session, 10)
    row = records(session)['casts'][key]['cast']['targets'][target]
    assert row['returned_position'] == {'x': 6, 'y': 4}
    physical = read_gameplay_state(session).world.physical_scene
    assert physical.positions['sentinel'].x == 6 and physical.positions['sentinel'].y == 4
    assert physical.positions[hero.id].y == 5


@pytest.mark.parametrize('field,value', [('remaining_rounds', -1), ('remaining_rounds', 11),
    ('last_world_tick', -1), ('remaining_rounds', True), ('last_world_tick', '0')])
async def test_corrupt_world_clock_refuses_without_rewriting_origin(db_session, fighter_battle, field, value):
    session, _, _, _ = fighter_battle
    key, _, _ = await stage(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['clock'][field] = value
    session.game_state = {**session.game_state, LEDGER: ledger}
    before = deepcopy(session.game_state)
    with pytest.raises(HTTPException) as error:
        await advance_world_banishments(db_session, session)
    assert error.value.status_code == 409 and session.game_state == before


async def test_multiplayer_absent_target_returns_without_receiving_others_rest_benefits(
        client, db_session, fighter_battle):
    from models import User, Character, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    from services.room_group_service import ensure_multiplayer_state
    from services.combat_banishment_service import begin_banishment
    session, hero, combat, headers = fighter_battle
    user = User(id=str(uuid4()), username='world-banishment-guest', password_hash='unused')
    guest = Character(id=str(uuid4()), user_id=user.id, session_id=session.id, is_player=True,
        name='Returning guest', char_class='Wizard', race='Human', level=3, hp_current=5,
        ability_scores=deepcopy(hero.ability_scores), derived={'hp_max': 20},
        class_resources={}, conditions=[], spell_slots={'1st': 0}, hit_dice_remaining=0)
    db_session.add_all([user, guest])
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    set_character_control(session, hero, user_id=hero.user_id)
    set_character_control(session, guest, user_id=user.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=user.id, character_id=guest.id, role='player')])
    hero.concentration = 'Banishment'
    combat.entity_positions = {**combat.entity_positions, guest.id: {'x': 7, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': guest.id}]
    await db_session.commit()
    await ensure_multiplayer_state(db_session, session.id)
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[guest.id], spell_level=4, cast_id='guest-world')
    enter_combat_clock(session, combat)
    await leave_combat_clock(db_session, session, combat)
    await handoff_banishments(db_session, session, combat, final_round_elapsed=0)
    await db_session.delete(combat)
    session.combat_active = False
    await db_session.commit()
    gh = {'Authorization': f'Bearer {create_token(user.id, user.username)}'}
    url = f'/game/sessions/{session.id}/rest?rest_type=short'
    denied = await client.post(url, headers=gh, json={'request_id': str(uuid4())})
    assert denied.status_code == 403, denied.text
    body = {'request_id': str(uuid4())}
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200 and result.json()['status'] == 'completed', result.text
    assert [actor['character_id'] for actor in result.json()['characters']] == [hero.id]
    for obj in (session, hero, guest):
        await db_session.refresh(obj)
    assert 'banishment' not in guest.class_resources
    assert (guest.hp_current, guest.spell_slots, guest.hit_dice_remaining) == (5, {'1st': 0}, 0)
    for auth in (headers, gh):
        public = await client.get(f'/game/sessions/{session.id}', headers=auth)
        assert public.status_code == 200 and LEDGER not in public.text
    before = await snapshot(db_session, session, guest)
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    assert await snapshot(db_session, session, guest) == before


async def test_saved_npc_other_conditions_continue_before_and_after_world_return(db_session, fighter_battle):
    from services.stoneskin_presence_service import retained_entities
    from services.combat_spell_effect_service import _apply_condition_to_enemy
    session, _, _, _ = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, remove_enemies=True)
    actor = next(actor for actor in retained_entities(session) if actor['id'] == target)
    _apply_condition_to_enemy(actor, 'blessed', 20, caster_id='other-source', spell_name='Bless',
        spell_level=1, is_concentration=False)
    await tick(db_session, session, 10)
    assert records(session)['casts'][key]['phase'] == 'finished'
    actor = next(actor for actor in retained_entities(session) if actor['id'] == target)
    assert actor['condition_durations']['blessed']['duration_rounds'] == 10
    assert not session.game_state['enemies']
    await tick(db_session, session, 10)
    assert not retained_entities(session)


@pytest.mark.parametrize('final,expected', [(0, 1), (1, 0)])
async def test_handoff_preserves_ready_trigger_anchor_before_due_turn(
        db_session, fighter_battle, final, expected):
    session, _, combat, _ = fighter_battle
    combat.current_turn_index = 1  # Release on the enemy's turn, not the caster's.
    await begin(db_session, fighter_battle, native='astral')
    combat.round_number, combat.current_turn_index = 11, 0
    moved = await handoff_banishments(db_session, session, combat, final_round_elapsed=final)
    assert records(session)['casts'][moved[0]]['clock']['remaining_rounds'] == expected
    # The kernel receives the caller's actual final interval, not wall-clock age.


async def test_simultaneous_world_returns_reserve_the_only_free_cell(db_session, fighter_battle):
    from services.combat_banishment_service import begin_banishment
    session, hero, combat, _ = fighter_battle
    await begin(db_session, fighter_battle, native='material')
    template = deepcopy(session.game_state['enemies'][0])
    target = {**template, 'id': 'second-target', 'class_resources': {}, 'conditions': [],
        'condition_durations': {}, 'source_monster_id': None}
    caster = {**deepcopy(target), 'id': 'second-caster', 'concentration': 'Banishment'}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], target, caster]}
    combat.entity_positions = {**combat.entity_positions, target['id']: {'x': 7, 'y': 5},
        caster['id']: {'x': 9, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': target['id']}, {'character_id': caster['id']}]
    await begin_banishment(db_session, session=session, combat=combat, caster_id=caster['id'],
        target_ids=[target['id']], spell_level=4, cast_id='second-source')
    combat.grid_data = {**combat.grid_data,
        **{f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}, '6_4': 'floor'}
    moved = await handoff_banishments(db_session, session, combat, final_round_elapsed=0)
    assert len(moved) == 2
    await db_session.delete(combat)
    session.combat_active = False
    session.game_state = {**session.game_state, 'enemies': []}
    await tick(db_session, session, 10)
    await db_session.commit()
    await db_session.refresh(session)
    targets = [target for row in records(session)['casts'].values() for target in row['cast']['targets'].values()]
    returned = [target for target in targets if target['status'] == 'returned']
    waiting = [target for target in targets if target['status'] == 'return_pending']
    assert len(returned) == len(waiting) == 1
    assert returned[0]['returned_position'] == {'x': 6, 'y': 4}
    assert waiting[0]['world_return_reason'] == 'no_space'
    assert not await advance_world_banishments(db_session, session)


async def test_later_handoff_does_not_retain_finished_actor_snapshot_again(db_session, fighter_battle):
    from models import CombatState
    from services.combat_banishment_service import begin_banishment
    from services.concentration_identity_service import record_concentration_transition
    from services.stoneskin_presence_service import retained_entities
    session, hero, _, _ = fighter_battle
    key, _, old_target = await stage(db_session, fighter_battle, remove_enemies=True)
    await tick(db_session, session, 11)
    assert not retained_entities(session)
    old_snapshot = deepcopy(records(session)['actors'][old_target])
    enemy = {**deepcopy(old_snapshot['actor']), 'id': 'new-target', 'source_monster_id': None}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    session.combat_active = True
    combat = CombatState(id=str(uuid4()), session_id=session.id, round_number=1,
        current_turn_index=0, turn_order=[{'character_id': hero.id}, {'character_id': enemy['id']}],
        entity_positions={hero.id: {'x': 5, 'y': 5}, enemy['id']: {'x': 6, 'y': 5}},
        grid_data={}, turn_states={})
    db_session.add(combat)
    hero.concentration = 'Banishment'
    record_concentration_transition(hero, 'Banishment')
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[enemy['id']], spell_level=4, cast_id='later-source')
    await handoff_banishments(db_session, session, combat, final_round_elapsed=0)
    await db_session.commit()
    await db_session.refresh(session)
    assert records(session)['casts'][key]['phase'] == 'finished'
    assert records(session)['actors'][old_target] == old_snapshot
    assert old_target not in session.game_state['_stoneskin_entities']
    assert 'new-target' in session.game_state['_stoneskin_entities']
