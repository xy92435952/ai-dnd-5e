"""A single command can leave and return before revision-time validation."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_mending_precontact import touch
from tests.integration.test_mending_perception import arrange
from tests.integration.test_mending_targets import world_target
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('rollback', [False, True])
async def test_closed_reaction_route_forgets_contact_before_outer_commit(client, db_session, fighter_battle, active, rollback):
    from services.combat_reaction_movement_service import execute_reaction_movement
    from services.long_casting_clock_service import enter_combat_clock
    s, c, combat, h = fighter_battle
    target = world_target(s, c)
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, 'physical-1': {'x': 6, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    casting_id = None
    if active:
        result = await post(client, s, h, 'start', body(c, await view(client, s, c, h), spell_name='Mending', target=target))
        casting_id = result['casting_id']
    else:
        await touch(client, (s, c, h), target)
    await db_session.refresh(s)
    await db_session.refresh(c)
    await db_session.refresh(combat)
    def contacts():
        state = read_gameplay_state(s).adjudication
        return state.long_castings[casting_id].execution.contacts if active else state.mending_contacts
    assert contacts()
    original = deepcopy(s.game_state)
    stale = read_gameplay_state(s)
    result = await execute_reaction_movement(db_session, session=s, combat=combat, actor=c,
        path=[{'x': 4, 'y': 5}, {'x': 5, 'y': 5}], protected_target_id=None)
    assert result['distance_ft'] == 10 and combat.entity_positions[c.id] == {'x': 5, 'y': 5}
    assert not contacts()
    # The legacy parsed-action executor may still carry its pre-move snapshot.
    from services.game_combat_action_steps import execute_attack_action
    from tests.unit.test_game_combat_action_steps import FakeCombatService
    enemies = deepcopy(original['enemies'])
    target_id = enemies[0]['id']
    execute_attack_action(session=s, combat_state=combat, positions=combat.entity_positions,
        state=deepcopy(original), enemies=enemies, player=c, player_id=c.id,
        player_derived=c.derived, player_conditions=[], action={'target_id': target_id},
        action_results=[], dice_display=[], executed_action_types=[], combat_service=FakeCombatService(),
        check_attack_range=lambda *args: (True, 1, None), distance=lambda *args: 1)
    assert not contacts()
    write_gameplay_state(s, stale)
    assert not contacts()
    if rollback:
        await db_session.rollback()
        await db_session.refresh(s)
        await db_session.refresh(combat)
        assert s.game_state == original and contacts()
    else:
        await db_session.commit()
        await db_session.refresh(s)
        assert not contacts()


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('rollback', [False, True])
async def test_two_real_transfers_in_one_transaction_forget_contact(client, db_session, player_cast, nested, rollback):
    from api.character_inventory_shop import transfer_character_item
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    if nested:
        symbol = {**peer.equipment['gear'][0], 'name': 'Holy Symbol', 'held': False}
        peer.equipment = {'shield': {'name': 'Shield', 'instance_id': 'shield-1', 'equipped': True,
            'holy_symbol': symbol, 'quantity': 1}, 'gear': []}
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    await db_session.refresh(c)
    original = deepcopy(s.game_state)
    if nested:
        peer.equipment = {**peer.equipment, 'shield': {**peer.equipment['shield'], 'equipped': False}}
    db_session.info['character_mutation_deferred_commit'] = True
    try:
        for source, destination in [(peer, c), (c, peer)]:
            await transfer_character_item(db=db_session, character_id=source.id,
                target_character_id=destination.id, item_name='Shield' if nested else 'Broken magic key',
                item_category='shield' if nested else 'gear', item_index=0)
        assert not read_gameplay_state(s).adjudication.mending_contacts
        if rollback:
            await db_session.rollback()
            await db_session.refresh(s)
            assert s.game_state == original
        else:
            await db_session.commit()
            await db_session.refresh(s)
            assert not read_gameplay_state(s).adjudication.mending_contacts
    finally:
        db_session.info.pop('character_mutation_deferred_commit', None)


async def test_stale_whole_state_cannot_restore_prepared_contact(client, db_session, player_cast):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    old = read_gameplay_state(s)
    moved = old.model_copy(deep=True)
    moved.world.physical_scene.positions[c.id].y += 1
    write_gameplay_state(s, moved)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    write_gameplay_state(s, old)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    # Only a new paid inspection may establish contact again.
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    assert read_gameplay_state(s).adjudication.mending_contacts


@pytest.mark.parametrize('moving', ['caster', 'holder', 'unrelated', 'stationary'])
async def test_teleport_excursion_invalidates_only_affected_contact(client, db_session, fighter_battle, moving):
    from services.combat_core_spell_service import apply_core_spell
    from services.long_casting_clock_service import enter_combat_clock
    from tests.integration.test_mending_targets import companion
    s, c, combat, h = fighter_battle
    equip(c)
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    other = await companion(db_session, s, c)
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, peer.id: {'x': 6, 'y': 5}, other.id: {'x': 8, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    await touch(client, (s, c, h), target)
    for entity in (s, c, combat): await db_session.refresh(entity)
    actor = peer if moving == 'holder' else other if moving == 'unrelated' else c
    origin = deepcopy(combat.entity_positions[actor.id])
    dest = {**origin, 'y': origin['y'] + (0 if moving == 'stationary' else 2)}
    for point in (dest, origin):
        await apply_core_spell(db_session, kind='teleport', caster_id=actor.id, spell_level=2,
            enemies=[], target_ids=[], session=s, combat=combat, destination=f"{point['x']}_{point['y']}")
    assert bool(read_gameplay_state(s).adjudication.mending_contacts) == (moving in {'unrelated', 'stationary'})
    c.conditions = ['blinded']
    await db_session.commit()
    candidates = (await view(client, s, c, h))['targets']
    assert bool(candidates) == (moving in {'unrelated', 'stationary'})


async def test_drop_and_pickup_same_item_same_holder_forgets_contact(client, db_session, fighter_battle):
    from services.combat_held_item_service import drop_held_item, pickup_ground_item
    from services.long_casting_clock_service import enter_combat_clock
    s, c, combat, h = fighter_battle
    equip(c)
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    peer.equipment = {'gear': [{**peer.equipment['gear'][0], 'held': True}]}
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, peer.id: {'x': 6, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    await touch(client, (s, c, h), target)
    for entity in (s, c, combat): await db_session.refresh(entity)
    dropped = drop_held_item(session=s, combat=combat, entity=peer, item_id='key-1', source='voluntary')
    pickup_ground_item(session=s, combat=combat, entity=peer, ground_item_id=dropped['ground_item_id'])
    assert peer.equipment['gear'][0]['instance_id'] == 'key-1'
    assert not read_gameplay_state(s).adjudication.mending_contacts


async def test_stow_then_draw_in_same_transaction_cannot_restore_contact(client, db_session, player_cast):
    from services.combat_held_item_service import change_item_hold
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    peer.equipment = {'gear': [{**peer.equipment['gear'][0], 'held': True}]}
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    for held in (False, True):
        change_item_hold(session=s, combat=None, entity=peer, category='gear', item_index=0,
            expected_name='Broken magic key', held=held)
    assert not read_gameplay_state(s).adjudication.mending_contacts


@pytest.mark.parametrize('fault', [None, 'before_commit', 'after_commit'])
async def test_move_http_replay_after_new_touch_does_not_invalidate_it_again(client, db_session, fighter_battle, monkeypatch, fault):
    from services.long_casting_clock_service import enter_combat_clock
    from services.combat_turn_state_service import save_turn_state
    s, c, combat, h = fighter_battle
    target = world_target(s, c)
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, 'physical-1': {'x': 6, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    touch_req, _ = await touch(client, (s, c, h), target)
    command = {'request_id': str(uuid4()), 'combat_id': combat.id, 'entity_id': c.id,
        'expected_turn_token': f'1:0:{c.id}', 'to_x': 5, 'to_y': 7}
    url = f'/game/combat/{s.id}/move'
    if fault:
        commit = AsyncSession.commit
        async def fail(db):
            if fault == 'after_commit':
                await commit(db)
            raise RuntimeError('movement commit fault')
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, 'commit', fail)
            with pytest.raises(RuntimeError, match='movement commit fault'):
                await client.post(url, headers=h, json=command)
        await db_session.refresh(s)
        await db_session.refresh(combat)
        assert bool(read_gameplay_state(s).adjudication.mending_contacts) == (fault == 'before_commit')
        assert combat.entity_positions[c.id]['y'] == (5 if fault == 'before_commit' else 7)
    first = await client.post(url, headers=h, json=command)
    assert first.status_code == 200, first.text
    back = await client.post(url, headers=h, json={**command, 'request_id': str(uuid4()), 'to_y': 5})
    assert back.status_code == 200, back.text
    await db_session.refresh(s)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    await post(client, s, h, 'touch', touch_req)
    await db_session.refresh(s)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    # A later turn grants a fresh inspection; old movement is only a receipt.
    await db_session.refresh(combat)
    combat.round_number += 1
    save_turn_state(combat, c.id, {'action_used': False, 'attacks_made': 0})
    await db_session.commit()
    await touch(client, (s, c, h), target)
    await db_session.refresh(s)
    saved = deepcopy(s.game_state)
    replay = await client.post(url, headers=h, json=command)
    assert replay.status_code == 200 and replay.json() == first.json()
    await db_session.refresh(s)
    assert s.game_state == saved and read_gameplay_state(s).adjudication.mending_contacts
