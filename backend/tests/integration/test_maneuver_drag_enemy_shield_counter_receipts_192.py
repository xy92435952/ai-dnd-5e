"""Native paid movement, dragged NPC Shield and exact combat receipts."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from api.combat.schemas import ReactionRequest
from models import Character, GameLog, User
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import grapple_sources
from services.combat_reaction_command_service import reaction_command_payload
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, hit_to_movement, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
DICE = [(20, 19), (20, 1), (20, 19), (6, 3), (6, 3), (10, 3), (20, 10), (8, 3)]
FIRST_CARRIER, FIRST_ENEMY = {'x': 4, 'y': 6}, {'x': 5, 'y': 6}
LAST_CARRIER, LAST_ENEMY = {'x': 3, 'y': 6}, {'x': 4, 'y': 6}


async def open_route(client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, label, control, can_counter):
    session, combat, hero, carrier, headers, attack, calls = maneuver_battle
    url = f'/game/combat/{session.id}'
    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    observer = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Counter observer',
        race='Human', char_class='Wizard', level=5, hp_current=30, ability_scores=scores,
        derived=calc_derived('Wizard', 5, scores), known_spells=['Counterspell'] if can_counter else [],
        prepared_spells=['Counterspell'] if can_counter else [], spell_slots={'3rd': 1} if can_counter else {}, equipment={}, is_player=False)
    db_session.add(observer)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], observer.id]}
    set_character_control(session, carrier, user_id=hero.user_id)
    set_character_control(session, observer, user_id=hero.user_id)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    carrier.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, ability_scores=scores, known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': 1}, conditions=[], condition_durations={},
        equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order[:2], {'character_id': observer.id, 'name': observer.name},
        combat.turn_order[2], {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = 3
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 6, 'y': 6},
        observer.id: {'x': 8, 'y': 7}, source.id: {'x': 5, 'y': 7}}
    combat.grid_data = {}
    await db_session.commit()

    set_dice, rolls = recorded_dice
    set_dice(d20=[19, 1, 19, 10], damage=[3, 3, 3, 3])
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': enemy_id})
    grabbed = await request(client, f'{label}-original-grapple', url + '/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    await db_session.refresh(session)
    assert grapple_sources(session.game_state['enemies'][0]['condition_durations']) == [carrier.id]
    assert (await request(client, f'{label}-carrier-ends', url + '/end-turn', headers,
                          await combat_turn_intent(session.id)))['next_turn_index'] == 4
    declaration = await combat_turn_intent(session.id, {'entity_id': source.id, 'action_type': 'attack',
                                                       'target_id': enemy_id, 'trigger': 'target_moves'})
    ready = await request(client, f'{label}-original-ready', url + '/ready-action', headers, declaration)
    assert ready['turn_state']['action_used'] and not ready['turn_state']['reaction_used']
    assert (await request(client, f'{label}-ready-ends', url + '/end-turn', headers,
                          await combat_turn_intent(session.id)))['next_turn_index'] == 0
    if control == 'ai':
        switched = await request(client, f'{label}-actual-handoff', f'/game/sessions/{session.id}/characters/{source.id}/controller',
                                 headers, {'kind': 'ai', 'policy': 'assist'})
        assert switched['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    fixture = session, combat, hero, carrier, headers, {**attack, 'expected_turn_token': turn_token(combat)}, calls
    _, damage, move, main = await hit_to_movement(client, fixture)
    capture(f'{label}-primary-damage', main, status=200, request=damage)
    assert main['total_damage'] == 12 and main['target_state']['hp_current'] == 88
    preview = await request(client, f'{label}-preview', url + '/reaction-move-preview', headers, move)
    assert preview['cost_ft'] == 10 and preview['budget_ft'] == 15
    moved = await request(client, f'{label}-original-maneuver-route', url + '/reaction', headers, move)
    released, release = moved, None
    if control == 'human':
        assert moved['pending_movement'] and moved['reaction_prompt']['trigger'] == 'readied_attack'
        assert moved['reaction_prompt']['movement_owner_id'] == carrier.id
        assert moved['reaction_prompt']['target_id'] == enemy_id
        assert moved['entity_positions'][carrier.id] == {'x': 4, 'y': 6}
        assert moved['entity_positions'][enemy_id] == {'x': 5, 'y': 6}
        assert (await request(client, f'{label}-replay-paid-first-step', url + '/reaction', headers, move)) == moved
        release = ready_choice(source, combat, moved['reaction_prompt'])
        released = await request(client, f'{label}-original-ready-release', url + '/reaction', headers, release)
    return source, observer, enemy_id, damage, move, main, release, released, rolls


async def battle_state(db, fixture):
    session, combat, hero, carrier, _, _, _ = fixture
    for item in (session, combat, hero, carrier):
        await db.refresh(item)
    logs = (await db.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    return {'game': deepcopy(session.game_state), 'turns': deepcopy(combat.turn_states),
            'positions': deepcopy(combat.entity_positions), 'source_resources': deepcopy(hero.class_resources),
            'turn_index': combat.current_turn_index, 'logs': sorted((row.id, row.content, row.log_type) for row in logs)}


async def summary(db, fixture, observer, source, enemy_id, rolls):
    session, combat, hero, carrier, _, _, _ = fixture
    for item in (session, combat, hero, carrier, observer):
        await db.refresh(item)
    enemy = next(entity for entity in session.game_state['enemies'] if entity['id'] == enemy_id)
    turns = combat.turn_states or {}
    return {'hp': enemy['hp_current'], 'enemy_slots': enemy['spell_slots'],
            'shield': 'shield_spell' in enemy.get('conditions', []),
            'grapple_sources': grapple_sources(enemy.get('condition_durations')),
            'carrier_position': combat.entity_positions[carrier.id], 'enemy_position': combat.entity_positions[enemy_id],
            'enemy_reaction_used': turns.get(enemy_id, {}).get('reaction_used', False),
            'ready_reaction_used': turns[source.id]['reaction_used'],
            'carrier_reaction_used': turns[carrier.id]['reaction_used'], 'carrier_movement_used': turns[carrier.id]['movement_used'],
            'counter_reaction_used': turns.get(observer.id, {}).get('reaction_used', False), 'counter_slots': observer.spell_slots,
            'attacks_made': turns[hero.id]['attacks_made'], 'superiority_dice': hero.class_resources['superiority_dice_remaining'],
            'dice': rolls.copy()}


def reaction_origin(character, body):
    return (f"reaction:{body['pending_reaction_id']}", character.id, reaction_command_payload(ReactionRequest(**body)))


@pytest.mark.parametrize('control,decision', [
    ('human', 'counterspell'), ('human', 'decline'), ('ai', 'counterspell'), ('ai', 'automatic'),
])
async def test_dragged_enemy_shield_resumes_paid_maneuver_and_refreshes_exact_receipts(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch, control, decision):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url = f'/game/combat/{session.id}'
    label = f'{control}-{decision}'
    if directory := os.environ.get('C192_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    can_counter = decision != 'automatic'
    source, observer, enemy, damage, move, main, release, stage, rolls = await open_route(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, label, control, can_counter)
    assert len({carrier.id, enemy, hero.id, source.id, observer.id}) == 5 and rolls == DICE

    origin_keys = [(f"damage:{damage['pending_attack_id']}", hero.id, damage), reaction_origin(carrier, move)]
    if release:
        origin_keys.append(reaction_origin(source, release))
    expected_fingerprints = {key: combat_command_fingerprint(payload) for key, _, payload in origin_keys}
    paid = None
    child = None
    if can_counter:
        assert stage.get('pending_counterspell') and stage['pending_movement']
        assert stage['pending_defense']
        waiting = await summary(db_session, maneuver_battle, observer, source, enemy, rolls)
        capture(f'{label}-waiting-state', waiting)
        assert waiting == {'hp': 88, 'enemy_slots': {'1st': 0}, 'shield': False,
            'grapple_sources': [carrier.id], 'carrier_position': FIRST_CARRIER, 'enemy_position': FIRST_ENEMY,
            'enemy_reaction_used': True, 'ready_reaction_used': True, 'carrier_reaction_used': True, 'carrier_movement_used': 25,
            'counter_reaction_used': False, 'counter_slots': {'3rd': 1}, 'attacks_made': 1, 'superiority_dice': 2, 'dice': DICE}
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == enemy
        assert window.cast_state['movement_owner_id'] == carrier.id and window.cast_state['parent_id'] == source.id
        registered = {origin['key']: (origin['actor_id'], combat_command_fingerprint(origin['payload']))
                      for origin in window.cast_state['movement_receipts']}
        for key, actor_id, _ in origin_keys:
            receipt = combat_receipt(session, key)
            assert receipt.combat_id == combat.id and receipt.actor_character_id == actor_id
            assert receipt.fingerprint == expected_fingerprints[key]
            assert registered[key] == (actor_id, receipt.fingerprint)
            assert receipt.response['pending_movement']
        capture(f'{label}-bound-fingerprints', expected_fingerprints)
        saved = await battle_state(db_session, maneuver_battle)

        waiting_root = await request(client, f'{label}-waiting-root', url + '/damage-roll', headers, damage)
        waiting_move = await request(client, f'{label}-waiting-move', url + '/reaction', headers, move)
        assert waiting_root['damage_roll'] == main['damage_roll'] and waiting_root['total_damage'] == 12
        for path, body, original in (('/damage-roll', damage, waiting_root), ('/reaction', move, waiting_move)):
            assert original['pending_counterspell'] and original['pending_movement']
            assert await request(client, f'{label}-exact-waiting-{body.get("reaction_type", "root")}', url + path,
                                 headers, body) == original
        if release:
            assert await request(client, f'{label}-exact-waiting-release', url + '/reaction', headers, release) == stage
        board = await request(client, f'{label}-reload-paid-defense', url, headers)
        owned = board['turn_states'][observer.id]['pending_spell_reaction']
        assert owned['trigger'] == 'spell_cast' and owned['caster_id'] == enemy and owned['spell_level'] == 1
        assert board['entities'][enemy]['hp_current'] == 88
        for private in ('parent_frame', 'movement_receipts', 'ready_enemy_weapon_shield_counterspell'):
            assert private not in str(board) and private not in str(waiting_move)
        paid = counter_choice(observer, combat, owned, decision,
                              **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
        for field in ('target_id', 'pending_reaction_id'):
            await request(client, f'{label}-forged-{field}', url + '/reaction', headers,
                          {**paid, field: str(uuid4())}, status=409)
        wrong_route = {**move, 'maneuver_move_path': move['maneuver_move_path'][:1]}
        await request(client, f'{label}-different-route-same-receipt', url + '/reaction', headers, wrong_route, status=409)
        if label == 'human-counterspell':
            outsider = User(id=str(uuid4()), username=f'c192-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(outsider)
            await db_session.commit()
            auth = {'Authorization': f'Bearer {create_token(outsider.id, outsider.username)}'}
            await request(client, f'{label}-outsider-child', url + '/reaction', auth, paid, status=403)
            await request(client, f'{label}-outsider-movement', url + '/reaction', auth, move, status=403)
        assert await battle_state(db_session, maneuver_battle) == saved
        assert (await summary(db_session, maneuver_battle, observer, source, enemy, rolls)) == waiting

        if decision == 'counterspell':
            for index, (key, _, _) in enumerate(origin_keys):
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = '0' * 64
                write_gameplay_state(session, state)
                await db_session.commit()
                stale = await battle_state(db_session, maneuver_battle)
                await request(client, f'{label}-stale-saved-receipt-{index}', url + '/reaction', headers, paid, status=409)
                assert await battle_state(db_session, maneuver_battle) == stale
                assert (await summary(db_session, maneuver_battle, observer, source, enemy, rolls)) == waiting
                state = read_gameplay_state(session)
                state.adjudication.combat_commands[key].fingerprint = expected_fingerprints[key]
                write_gameplay_state(session, state)
                await db_session.commit()
        child = await request(client, f'{label}-actual-counter-child', url + '/reaction', headers, paid)
        assert child['reaction_effect']['counterspelled'] is (decision == 'counterspell')
        assert not child['pending_movement'] and not child['pending_counterspell']
    else:
        assert not stage['pending_movement'] and not stage.get('pending_counterspell')

    terminal_root = await request(client, f'{label}-terminal-damage-root', url + '/damage-roll', headers, damage)
    terminal_move = await request(client, f'{label}-terminal-movement-root', url + '/reaction', headers, move)
    assert terminal_root['damage_roll'] == main['damage_roll'] and terminal_root['total_damage'] == 12
    assert terminal_root['maneuver_damage'] == main['maneuver_damage']
    assert not terminal_root['pending_movement'] and not terminal_root.get('pending_counterspell')
    assert not terminal_move['pending_movement'] and not terminal_move.get('pending_counterspell')
    route = terminal_move['reaction_effect']
    assert route['path'] == move['maneuver_move_path'] and route['cost_ft'] == route['distance_ft'] == 10
    assert route['budget_ft'] == 15 and route['from'] == {'x': 5, 'y': 6} and route['to'] == LAST_CARRIER
    (ready,) = route['ready_action_results']
    hit = decision == 'counterspell'
    assert ready['actor_id'] == source.id and ready['target_id'] == enemy and ready['turn_state']['reaction_used']
    roll = ready['attack_result']
    assert roll['d20'] == 10 and roll['attack_total'] == 17 and roll['hit'] is hit
    assert roll['target_ac'] == (15 if hit else 20) and ready['damage'] == (5 if hit else 0)
    effect = ready['reaction_effect']
    assert effect['caster_id'] == enemy and effect['slot_used'] == '1st' and effect['slot_level'] == 1
    assert effect['counterspelled'] is hit and effect['hit_blocked'] is not hit
    if hit:
        assert ready['damage_roll']['rolls'] == [3] and ready['damage_roll']['total'] == 5
        (fee,) = [event for event in effect['counterspell_events'] if event['kind'] == 'paid']
        assert fee['caster_id'] == observer.id and fee['slot_level'] == 3
    if child:
        assert child['reaction_movement_result'] == route

    facts = await summary(db_session, maneuver_battle, observer, source, enemy, rolls)
    capture(f'{label}-terminal-state', facts)
    assert facts == {'hp': 83 if hit else 88, 'enemy_slots': {'1st': 0}, 'shield': not hit,
        'grapple_sources': [carrier.id], 'carrier_position': LAST_CARRIER, 'enemy_position': LAST_ENEMY,
        'enemy_reaction_used': True, 'ready_reaction_used': True, 'carrier_reaction_used': True, 'carrier_movement_used': 25,
        'counter_reaction_used': hit, 'counter_slots': {'3rd': int(not hit)} if can_counter else {},
        'attacks_made': 1, 'superiority_dice': 2, 'dice': DICE}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    for key, actor_id, _ in origin_keys:
        receipt = combat_receipt(session, key)
        assert receipt.actor_character_id == actor_id and receipt.fingerprint == expected_fingerprints[key]
        assert not receipt.response['pending_movement']
    final_state = await battle_state(db_session, maneuver_battle)
    if release:
        release_terminal = await request(client, f'{label}-terminal-release', url + '/reaction', headers, release)
        assert not release_terminal['pending_movement'] and release_terminal['reaction_movement_result'] == route
    repeats = [('root', '/damage-roll', damage, terminal_root), ('movement', '/reaction', move, terminal_move)]
    if paid:
        repeats.append(('counter', '/reaction', paid, child))
    if release:
        repeats.append(('release', '/reaction', release, release_terminal))
    for name, path, body, original in repeats:
        for index in range(2):
            assert await request(client, f'{label}-exact-terminal-{name}-{index}', url + path, headers, body) == original
    assert (await battle_state(db_session, maneuver_battle)) == final_state and rolls == DICE
