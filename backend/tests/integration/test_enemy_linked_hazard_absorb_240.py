"""Native receipts for enemy wards on linked movement terrain contacts."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_pushing_service import plan_push
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.combat_ready_action_service import build_ready_attack_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt, refresh
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_opportunity_hit_maneuvers import setup as setup_opportunity
from tests.integration.test_opportunity_precision import make_master
from tests.integration.test_pushing_indomitable_hazards import HAZARD
from tests.integration.test_reaction_move_indomitable_hazards import prepare_root
from tests.integration.test_reaction_pushing import select
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration

MODES = ('automatic', 'exhausted', 'spent', 'decline', 'counter')
PUSH_DICE = [(20, 17), (8, 3), (20, 1), (10, 5), (6, 5), (20, 1)]
PASSENGER_DICE = [(6, 5), (20, 1)]


def ward(mode, enemy_id='target'):
    return {'id': enemy_id, 'name': 'Fire ward', 'hp_current': 100,
        'char_class': 'Wizard', 'level': 5, 'size': 'Medium', 'equipment': {},
        'class_resources': {}, 'known_spells': ['Absorb Elements'],
        'prepared_spells': ['Absorb Elements'], 'spell_slots': {'1st': int(mode != 'exhausted')},
        'conditions': [], 'condition_durations': {}}


def set_enemy_reaction(combat, enemy_id, mode):
    if mode == 'spent':
        save_turn_state(combat, enemy_id, {**get_turn_state(combat, enemy_id), 'reaction_used': True})


def terrain_damage(mode):
    return 2 if mode in {'automatic', 'decline'} else 5


async def add_observer(db, session, combat, hero, mode):
    if mode not in {'counter', 'decline'}:
        return None, None
    return await add_counter_guest(db, session, combat, hero, position=11)


async def finish_hazard(client, db, *, session, combat, owner, url, host, command, opening,
        observer, guest, mode, enemy_id, contact, initial_hp, rolls, original_dice, monkeypatch=None):
    await refresh(db, session, combat, owner)
    assert rolls == original_dice
    if not observer:
        return opening
    await refresh(db, observer)
    enemy = next(row for row in session.game_state['enemies'] if row['id'] == enemy_id)
    assert opening['pending_movement'] and opening['pending_counterspell']
    assert opening.get('reaction_prompt') is None
    assert combat.entity_positions[enemy_id] == contact
    assert enemy['hp_current'] == initial_hp and enemy['spell_slots'] == {'1st': 0}
    assert get_turn_state(combat, enemy_id)['reaction_used'] and observer.spell_slots == {'3rd': 1}
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert window.caster_id == enemy_id and window.pending_snapshot['hazard']['rolled_damage'] == 5
    assert window.pending_snapshot['saving_throw']['d20'] == 1
    host_board = await request(client, f'{enemy_id}-host-view', url, host)
    assert (host_board['turn_states'].get(observer.id) or {}).get('pending_spell_reaction') is None
    prompt = await guest_prompt(client, f'{enemy_id}-guest-view', url, guest, observer, enemy_id)
    assert prompt['enemy_hazard_absorb_counterspell'] and prompt['hazard_target_id'] == enemy_id
    assert prompt['instant_spell_id'] == window.pending_spell_id
    assert await request(client, f'{enemy_id}-pending-receipt', url + '/reaction', host, command) == opening
    if mode == 'counter':
        decision = counter_choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
        await request(client, f'{enemy_id}-wrong-observer', url + '/reaction', host, decision, status=403)
        await request(client, f'{enemy_id}-wrong-target', url + '/reaction', guest,
            {**decision, 'target_id': owner.id}, status=409)
    else:
        decision = counter_choice(observer, combat, prompt, 'decline')
    if monkeypatch and mode == 'counter':
        gameplay = read_gameplay_state(session)
        key = f"reaction:{command['pending_reaction_id']}"
        old = gameplay.adjudication.combat_commands[key].fingerprint
        gameplay.adjudication.combat_commands[key].fingerprint = '0' * 64
        write_gameplay_state(session, gameplay)
        await db.commit()
        await request(client, f'{enemy_id}-changed-parent', url + '/reaction', guest, decision, status=409)
        await refresh(db, session, combat, observer)
        assert observer.spell_slots == {'3rd': 1} and rolls == original_dice
        gameplay = read_gameplay_state(session)
        gameplay.adjudication.combat_commands[key].fingerprint = old
        write_gameplay_state(session, gameplay)
        await db.commit()
        from services import state_revision_service

        before = deepcopy((session.game_state, combat.entity_positions, combat.turn_states, session.combat_revision))

        async def reject_commit(connection, changed_session, **kwargs):
            changed_enemy = next(row for row in changed_session.game_state['enemies'] if row['id'] == enemy_id)
            assert changed_enemy['hp_current'] == initial_hp - 5
            receipts = read_gameplay_state(changed_session).adjudication.combat_commands
            assert not receipts[key].response.get('pending_movement')
            assert receipts[f"reaction:{decision['pending_reaction_id']}"].response
            raise RuntimeError('linked terrain terminal receipt rolled back')

        with monkeypatch.context() as fault:
            fault.setattr(state_revision_service, 'commit_revisioned', reject_commit)
            with pytest.raises(RuntimeError, match='linked terrain terminal receipt rolled back'):
                await client.post(url + '/reaction', headers=guest, json=decision)
        await refresh(db, session, combat, observer)
        assert (session.game_state, combat.entity_positions, combat.turn_states, session.combat_revision) == before
        assert observer.spell_slots == {'3rd': 1} and rolls == original_dice
        assert await request(client, f'{enemy_id}-rollback-parent', url + '/reaction', host, command) == opening

    child = await request(client, f'{enemy_id}-resolve', url + '/reaction', guest, decision)
    assert not child.get('pending_counterspell') and not child.get('pending_movement'), child
    assert child['hazard']['rolled_damage'] == 5 and child['hazard']['saving_throw']['d20'] == 1
    assert child['hazard']['damage'] == terrain_damage(mode)
    assert child['reaction_effect']['absorb_elements']['counterspelled'] is (mode == 'counter')
    assert await request(client, f'{enemy_id}-child-replay', url + '/reaction', guest, decision) == child
    await refresh(db, session, combat, observer)
    assert observer.spell_slots == {'3rd': int(mode == 'decline')}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    return await request(client, f'{enemy_id}-resumed-parent', url + '/reaction', host, command)


@pytest.mark.parametrize('origin,mode', [
    pytest.param(origin, mode, id=f'{mode}-{origin}')
    for mode in MODES for origin in ('ready', 'opportunity')
] + [pytest.param('declared-ready', 'decline', id='decline-declared-ready')])
async def test_linked_pushing_opens_enemy_terrain_defense(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, origin, mode):
    session, hero, combat, host, _, ally = shield_battle
    die, rolls = recorded_dice
    enemy_fields = ward(mode)
    declaration = None
    if origin == 'opportunity':
        session, actor, combat, host, url, root, plan_calls, trigger, prompt = await setup_opportunity(
            client, db_session, shield_battle, combat_turn_intent, die, monkeypatch, 'pushing',
            enemy_change=enemy_fields)
    else:
        url, root, plan_calls = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
            monkeypatch, 'dash', ready=False)
        actor = hero
        make_master(session, actor)
        actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(enemy_fields)
        enemies[0]['derived']['ac'] = 20
        session.game_state = {**session.game_state, 'enemies': enemies}
        if origin == 'declared-ready':
            set_character_control(session, ally, user_id=session.user_id)
            combat.current_turn_index = 0
            root = {**root, 'combat_id': combat.id}
            await db_session.commit()
            declaration = {'entity_id': actor.id, 'action_type': 'attack', 'target_id': 'target',
                'trigger': 'target_moves', 'combat_id': combat.id, 'expected_turn_token': f'1:0:{actor.id}',
                'request_id': str(uuid4())}
            declared = await request(client, 'weapon Ready declaration', url + '/ready-action', host, declaration)
            assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
            for index in range(2):
                advanced = await request(client, 'advance to AI mover', url + '/end-turn', host,
                    await combat_turn_intent(session.id))
                assert advanced['next_turn_index'] == index + 1
        else:
            save_turn_state(combat, actor.id, {**get_turn_state(combat, actor.id), 'action_used': True,
                'ready_action': build_ready_attack_payload(actor_id=actor.id, actor_name=actor.name,
                    target_id='target', target_name='Fire ward')})
            await db_session.commit()
        initial = await request(client, 'original ai', url + '/ai-turn', host, root)
        assert initial['pending_movement'] and initial['reaction_prompt']['trigger'] == 'readied_attack'
        trigger = choice(actor, combat, initial['reaction_prompt'])
        die(d20=[17], damage=[3, 3])
        release = await request(client, 'release ready', url + '/reaction', host, trigger)
        prompt = release['reaction_prompt']
        assert prompt['maneuver_stage'] == 'hit'
    await db_session.refresh(session)
    await db_session.refresh(combat)
    push = plan_push(combat, source_id=actor.id, target_id='target', distance_ft=15)
    point = push['path'][0]
    combat.grid_data = {f"{point['x']}_{point['y']}": deepcopy(HAZARD)}
    set_enemy_reaction(combat, 'target', mode)
    observer, guest = await add_observer(db_session, session, combat, hero, mode)
    await db_session.commit()
    die(d20=[1, 1], damage=[5, 5])
    command = select(actor, combat, prompt)
    opening = await request(client, 'linked push terrain', url + '/reaction', host, command)
    response = await finish_hazard(client, db_session, session=session, combat=combat, owner=actor,
        url=url, host=host, command=command, opening=opening, observer=observer, guest=guest,
        mode=mode, enemy_id='target', contact=point, initial_hp=89, rolls=rolls, original_dice=PUSH_DICE,
        monkeypatch=monkeypatch if origin == 'ready' else None)
    assert not response.get('pending_movement') and not response.get('pending_counterspell'), response
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert combat.entity_positions['target'] == push['to']
    assert combat.turn_states['target']['movement_used'] == (1 if origin == 'opportunity' else 2)
    assert combat.turn_states[actor.id]['reaction_used']
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert plan_calls.await_count == 1
    enemy = session.game_state['enemies'][0]
    assert (enemy['hp_current'], enemy['spell_slots']) == (89 - terrain_damage(mode), {'1st': int(mode == 'spent')}), (
        enemy, rolls, response)
    assert get_turn_state(combat, 'target')['reaction_used'] is (mode != 'exhausted')
    assert await request(client, 'terminal linked push replay', url + '/reaction', host, command) == response
    release_replayed = await request(client, 'terminal linked release', url + '/reaction', host, trigger)
    assert not release_replayed.get('pending_movement')
    assert await request(client, 'terminal linked release replay', url + '/reaction', host, trigger) == release_replayed
    if declaration:
        ready_final = await request(client, 'terminal Ready declaration', url + '/ready-action', host, declaration)
        assert ready_final['turn_state']['action_used']
        assert await request(client, 'terminal Ready declaration replay', url + '/ready-action', host,
            declaration) == ready_final
    if observer:
        ai_final = await request(client, 'terminal ai original', url + '/ai-turn', host, root)
        assert not ai_final.get('pending_movement') and not ai_final.get('pending_counterspell')
        assert await request(client, 'terminal ai replay', url + '/ai-turn', host, root) == ai_final
    assert rolls == PUSH_DICE and plan_calls.await_count == 1


@pytest.mark.parametrize('mode', MODES)
async def test_dragged_enemy_uses_own_terrain_defense(client, db_session, maneuver_battle, recorded_dice, monkeypatch, mode):
    session, combat, hero, carrier, host, _, _ = maneuver_battle
    url, endpoint, move, damage_body = await prepare_root(client, db_session, maneuver_battle)
    passenger = ward(mode, 'fire-ward-passenger')
    passenger.update(conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}},
        derived={'hp_max': 100, 'ac': 12, 'base_speed': 30}, speed=30)
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], passenger]}
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    combat.entity_positions = {**combat.entity_positions, passenger['id']: {'x': 5, 'y': 7}}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger['id'], 'name': passenger['name'], 'is_enemy': True}]
    combat.grid_data = {'4_7': deepcopy(HAZARD)}
    set_enemy_reaction(combat, passenger['id'], mode)
    observer, guest = await add_observer(db_session, session, combat, hero, mode)
    await db_session.commit()
    die, rolls = recorded_dice
    rolls.clear()
    die(d20=[1], damage=[5])
    opening = await request(client, 'dragged enemy terrain', url + endpoint, host, move)
    response = await finish_hazard(client, db_session, session=session, combat=combat, owner=carrier,
        url=url, host=host, command=move, opening=opening, observer=observer, guest=guest,
        mode=mode, enemy_id=passenger['id'], contact={'x': 4, 'y': 7}, initial_hp=100,
        rolls=rolls, original_dice=PASSENGER_DICE, monkeypatch=monkeypatch)
    assert not response.get('pending_movement') and not response.get('pending_counterspell'), response
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    moved = next(row for row in session.game_state['enemies'] if row['id'] == passenger['id'])
    assert combat.entity_positions[carrier.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[passenger['id']] == {'x': 3, 'y': 7}
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    assert combat.turn_states[carrier.id]['reaction_used']
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert (moved['hp_current'], moved['spell_slots']) == (100 - terrain_damage(mode), {'1st': int(mode == 'spent')}), (
        moved, rolls, response)
    assert get_turn_state(combat, passenger['id'])['reaction_used'] is (mode != 'exhausted')
    assert await request(client, 'terminal carrier replay', url + '/reaction', host, move) == response
    root_final = await request(client, 'terminal original attack', url + '/damage-roll', host, damage_body)
    assert not root_final.get('pending_movement')
    assert await request(client, 'terminal original attack replay', url + '/damage-roll', host, damage_body) == root_final
    assert rolls == PASSENGER_DICE
