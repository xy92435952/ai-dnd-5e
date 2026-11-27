"""Native round and encounter-end ticks reconcile protected grapples at final heights."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, Module
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import grapple_sources
from services.dnd_rules import default_death_saves
from services.game_combat_setup_service import _authored_battlefield
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_ai_move_feather_fall_248 import set_ai_carrier
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, fall_choice, grouped_prompt,
)
from tests.integration.test_voluntary_drag_feather_fall_247 import (
    move_body, native, prepare_voluntary_drag, read_fall,
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


def put_carrier_last(combat, carrier_id):
    owner = next(row for row in combat.turn_order if row['character_id'] == carrier_id)
    combat.turn_order = [row for row in combat.turn_order if row['character_id'] != carrier_id] + [owner]
    combat.current_turn_index = len(combat.turn_order) - 1


async def update_sole_ledge(db, session, combat, *, y, height, label):
    module = await db.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    parsed['scenes'][0]['battlefield']['cells'][0].update(y=y, fall_from_z_ft=height, label=label)
    module.parsed_content = parsed
    grid = {k: value for k, value in combat.grid_data.items()
        if k not in {'_authored_fall_cells', '4_6', '4_7'}}
    combat.grid_data = {**grid, **_authored_battlefield(module, session.game_state)}
    assert set(combat.grid_data['_authored_fall_cells']) == {f'4_{y}'}


async def prepare_enemy_passenger(db, session, combat, carrier, passenger):
    enemy = session.game_state['enemies'][0]
    positions = deepcopy(combat.entity_positions)
    positions[enemy['id']], positions[passenger.id] = positions[passenger.id], positions[enemy['id']]
    combat.entity_positions = positions
    passenger.conditions, passenger.condition_durations = [], {}
    session.game_state = {**session.game_state,
        'enemies': [{**enemy, 'conditions': ['grappled'],
            'condition_durations': {'grappled': {'source_id': carrier.id}}}]}
    # The enemy stays at the original height, so the round changes a
    # condition on enemy storage when the grappler's square descends.
    await update_sole_ledge(db, session, combat, y=6, height=20, label='Carrier ledge')
    return SimpleNamespace(id=enemy['id'])


@pytest.mark.parametrize('variant', [
    'ally-ai', 'enemy-ai', 'paired', 'enemy-passenger', 'retained-source', 'partial-descent',
])
async def test_protected_grapple_clock_reconciles_actual_final_geometry(
        client, db_session, authored_reaction_drop, monkeypatch, variant):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'both' if variant == 'paired' else 'passenger')
    ai = variant in {'ally-ai', 'enemy-ai'}
    enemy_target = variant == 'enemy-passenger'
    partial = variant == 'partial-descent'
    start_height = 80 if partial else 20
    if partial:
        combat.entity_positions = {key: {**point, 'z': start_height}
            for key, point in combat.entity_positions.items()}
        await update_sole_ledge(db_session, session, combat, y=7, height=start_height, label='High ledge')
    if enemy_target:
        passenger = await prepare_enemy_passenger(db_session, session, combat, carrier, passenger)
    if variant == 'retained-source':
        # One source has a 20-foot natural reach. The ordinary 5-foot
        # grappler must release even though the long-reach source remains.
        hero.derived = {**hero.derived, 'grapple_reach_ft': 20}
        passenger.condition_durations = {'grappled': {'source_id': carrier.id,
            'source_ids': [carrier.id, hero.id]}}
    put_carrier_last(combat, carrier.id)
    await db_session.commit()
    plan = None
    if ai:
        carrier_id, command, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage',
            enemy=variant == 'enemy-ai')
    else:
        carrier_id, command = carrier.id, move_body(combat, carrier)

    before = list(rolls)
    original_tick = world_tick(session)
    url = f'/game/combat/{session.id}'
    first = await native(client, url, '/ai-turn' if ai else '/move', host if ai else guest, command)
    assert first['pending_movement']
    falling = carrier if enemy_target else passenger
    board, prompt = await read_fall(client, url, host, caster, falling if variant != 'paired' else carrier)
    assert board['entity_positions'][carrier_id] == {**CARRIER_DROP, 'z': start_height}
    assert board['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': start_height}
    assert 'grappled' in board['entities'][passenger.id]['conditions']
    selection = [falling]
    if variant == 'paired':
        assert grouped_prompt(board, caster, carrier, passenger) == prompt
        selection = [carrier, passenger]
    choice = fall_choice(caster, combat, prompt, selection)
    protected = await native(client, url, '/reaction', host, choice)
    assert not protected['pending_movement']
    drop = CARRIER_DROP if enemy_target else PASSENGER_DROP
    assert protected['entity_positions'][falling.id] == {**drop, 'z': start_height}
    await db_session.refresh(combat)
    assert combat.turn_states[carrier_id]['movement_used'] == 2

    endpoint, operator = ('/ai-turn', host) if ai else ('/end-turn', guest)
    advance = command if ai else {'combat_id': combat.id, 'request_id': str(uuid4()),
        'expected_turn_token': turn_token(combat)}
    await native(client, url, endpoint, guest if ai else host, advance, status=403)
    completed = await native(client, url, endpoint, operator, advance)
    assert completed['round_number'] == 2 and completed['next_turn_index'] == 0
    assert not completed.get('reaction_prompt')
    landed = await native(client, url, '', host)
    other_view = await native(client, url, '', guest)
    carrier_z = 0 if variant == 'paired' or enemy_target else start_height
    passenger_z = start_height if enemy_target else max(0, start_height - 60)
    expected_sources = [carrier_id] if variant == 'paired' else [hero.id] if variant == 'retained-source' else []
    for view in (landed, other_view):
        assert view['entity_positions'][carrier_id] == {**CARRIER_DROP, 'z': carrier_z}
        assert view['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': passenger_z}
        visible = view['entities'][passenger.id]
        assert ('grappled' in visible['conditions']) == bool(expected_sources)
        assert grapple_sources(visible['condition_durations']) == expected_sources
        assert 'prone' not in visible['conditions']
        assert visible['hp_current'] == (100 if enemy_target else 30)

    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session) == original_tick + 1 and caster.spell_slots == {'1st': 1}
    if enemy_target:
        persisted = session.game_state['enemies'][0]
        assert 'grappled' not in persisted['conditions'] and not grapple_sources(persisted['condition_durations'])
    else:
        await db_session.refresh(passenger)
        assert grapple_sources(passenger.condition_durations) == expected_sources
    assert await native(client, url, endpoint, operator, advance) == completed
    await db_session.refresh(session)
    assert world_tick(session) == original_tick + 1
    assert rolls == before and not any(queues.values())
    if plan is not None:
        plan.assert_awaited_once()
    if partial:
        descent = next(row for row in landed['feather_fall_descents'] if row['character_id'] == passenger.id)
        assert descent['protected'] and descent['remaining_feet'] == 20 and descent['remaining_rounds'] == 9
        # The just-started round is untouched. Closing it must leave the saved
        # descent at twenty feet and hand the remaining spell to exploration.
        ended = await native(client, url, '/end', host, {'combat_id': combat.id, 'request_id': str(uuid4())})
        assert ended['combat_over']
        await db_session.refresh(session)
        assert world_tick(session) == original_tick + 1
        assert read_gameplay_state(session).world.physical_scene.positions[passenger.id].z == 20
        assert rolls == before


async def test_protected_rescue_passenger_safe_descent_breaks_both_links(
        client, db_session, authored_reaction_drop):
    _, session, combat, _, carrier, caster, passenger, host, guest, queues, rolls = authored_reaction_drop
    await prepare_voluntary_drag(db_session, authored_reaction_drop, 'passenger')
    put_carrier_last(combat, carrier.id)
    passenger.hp_current = 0
    passenger.conditions, passenger.condition_durations = ['unconscious', 'prone'], {}
    passenger.death_saves = default_death_saves(stable=True)
    await db_session.commit()
    before = list(rolls)
    tick = world_tick(session)
    url = f'/game/combat/{session.id}'
    move = move_body(combat, carrier)
    rescue = {key: value for key, value in move.items() if key not in {'to_x', 'to_y'}}
    rescue.update(request_id=str(uuid4()), action_text='rescue_drag', target_id=passenger.id)
    await native(client, url, '/action', guest, rescue)
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, passenger)
    paid = await native(client, url, '/reaction', host, fall_choice(caster, combat, prompt, [passenger]))
    assert not paid['pending_movement']
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    assert carrier.class_resources['rescue_target'] == passenger.id
    assert passenger.class_resources['assisted_by'] == carrier.id

    command = {'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
    final = await native(client, url, '/end-turn', guest, command)
    assert final['round_number'] == 2
    view = await native(client, url, '', host)
    assert view['entity_positions'][carrier.id] == CARRIER_DROP
    assert view['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    for entity in (carrier, passenger, session, caster):
        await db_session.refresh(entity)
    assert not carrier.class_resources.get('rescue_target')
    assert not passenger.class_resources.get('assisted_by')
    assert passenger.hp_current == 0 and passenger.death_saves['stable']
    assert passenger.death_saves['failures'] == 0
    assert caster.spell_slots == {'1st': 1} and world_tick(session) == tick + 1
    assert await native(client, url, '/end-turn', guest, command) == final
    assert rolls == before and not any(queues.values())


async def test_real_exit_earns_protected_descent_and_hands_off_without_stale_grapple(
        client, db_session, authored_reaction_drop):
    _, session, combat, _, carrier, caster, passenger, host, guest, queues, rolls = authored_reaction_drop
    await prepare_voluntary_drag(db_session, authored_reaction_drop, 'passenger')
    combat.turn_order = [row for row in combat.turn_order if row['character_id'] == carrier.id] + [
        row for row in combat.turn_order if row['character_id'] != carrier.id]
    combat.current_turn_index = 0
    await db_session.commit()
    tick, before = world_tick(session), list(rolls)
    url = f'/game/combat/{session.id}'
    move = move_body(combat, carrier)
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, passenger)
    protected = await native(client, url, '/reaction', host, fall_choice(caster, combat, prompt, [passenger]))
    assert not protected['pending_movement'] and protected['entity_positions'][passenger.id] == PASSENGER_DROP
    for entity in (session, combat, passenger):
        await db_session.refresh(entity)
    assert world_tick(session) == tick
    assert combat.current_turn_index == 0 and combat.turn_states[carrier.id]['movement_used'] == 2
    assert 'grappled' in passenger.conditions

    command = {'combat_id': combat.id, 'request_id': str(uuid4())}
    await native(client, url, '/end', guest, command, status=403)
    ended = await native(client, url, '/end', host, command)
    assert ended['combat_over'] and ended['outcome'] == 'ended'
    for entity in (session, passenger, caster):
        await db_session.refresh(entity)
    assert not session.combat_active
    assert (await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))) is None
    physical = read_gameplay_state(session).world.physical_scene
    assert physical.positions[carrier.id].model_dump() == CARRIER_DROP
    assert physical.positions[passenger.id].model_dump() == {**PASSENGER_DROP, 'z': 0}
    assert 'grappled' not in passenger.conditions and not grapple_sources(passenger.condition_durations)
    assert passenger.hp_current == 30 and 'prone' not in passenger.conditions
    assert caster.spell_slots == {'1st': 1} and world_tick(session) == tick + 1
    assert await native(client, url, '/end', host, command) == ended
    await db_session.refresh(session)
    assert world_tick(session) == tick + 1 and rolls == before and not any(queues.values())
