"""Native paid push and Ready weapon stay bound while enemy Shield resolves."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, User
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
DICE = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3), (20, 10), (8, 3)]
FIRST_SQUARE = {'x': 5, 'y': 7}
DESTINATION = {'x': 5, 'y': 9}


async def configure(client, db, fixture, combat_turn_intent, label, *, human, observer):
    session, combat, hero, counter, headers, url, _ = fixture
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(name='Pushed wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
                 ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                 known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, size='Medium',
                 conditions=[], condition_durations={})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()
    source = await human_ready_source(db, session, combat, identity=str(uuid4()))
    counter.char_class, counter.level = 'Wizard', 5
    counter.derived = calc_derived('Wizard', 5, counter.ability_scores)
    counter.known_spells = counter.prepared_spells = ['Counterspell'] if observer else []
    counter.spell_slots = {'3rd': 1} if observer else {}
    counter.equipment = {}
    outgoing = enemy['id']
    combat.entity_positions = {**combat.entity_positions, outgoing: {'x': 5, 'y': 6},
                               counter.id: {'x': 8, 'y': 7}, source.id: {'x': 6, 'y': 7}}
    combat.grid_data = {}
    combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db.commit()

    ready_body = {'entity_id': source.id, 'action_type': 'attack', 'target_id': outgoing, 'trigger': 'target_moves',
                  'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declaration = await request(client, f'{label}-declare', url + '/ready-action', headers, ready_body)
    assert declaration['turn_state']['action_used'] and not declaration['turn_state']['reaction_used']
    ended = await request(client, f'{label}-end-ready-turn', url + '/end-turn', headers,
                          await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    if not human:
        switched = await request(client, f'{label}-control', f'/game/sessions/{session.id}/characters/{source.id}/controller',
                                 headers, {'kind': 'ai', 'policy': 'assist'})
        assert switched['character_id'] == source.id and switched['controller']['kind'] == 'ai'
    await db.refresh(combat)
    assert combat.turn_states[source.id]['ready_action']['target_id'] == outgoing
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    return source, outgoing


async def stored(db, fixture):
    session, combat, hero, counter, _, _, _ = fixture
    for entity in (session, combat, hero, counter):
        await db.refresh(entity)
    logs = (await db.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    return {'state': deepcopy(session.game_state), 'turns': deepcopy(combat.turn_states),
            'positions': deepcopy(combat.entity_positions), 'turn_index': combat.current_turn_index,
            'caster_slots': deepcopy(counter.spell_slots), 'hero_resources': deepcopy(hero.class_resources),
            'logs': sorted((row.id, row.content, row.log_type) for row in logs)}


def summarize(snapshot, hero, source, counter, enemy_id, rolls):
    enemy = next(entity for entity in snapshot['state']['enemies'] if entity['id'] == enemy_id)
    turns = snapshot['turns']
    return {'hp': enemy['hp_current'], 'enemy_slots': enemy['spell_slots'],
            'shield': 'shield_spell' in enemy.get('conditions', []), 'position': snapshot['positions'][enemy_id],
            'enemy_reaction_spent': turns.get(enemy_id, {}).get('reaction_used', False),
            'ready_reaction_spent': turns[source.id]['reaction_used'],
            'counter_reaction_spent': turns[counter.id]['reaction_used'],
            'counter_slots': snapshot['caster_slots'], 'superiority_dice': snapshot['hero_resources']['superiority_dice_remaining'],
            'primary_attacks': turns[hero.id]['attacks_made'], 'dice': rolls.copy()}


@pytest.mark.parametrize('controller,choice', [
    ('human', 'counterspell'), ('human', 'decline'), ('ai', 'counterspell'), ('ai', 'automatic'),
])
async def test_enemy_shield_waits_inside_original_pushing_damage(
        client, db_session, pushing_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, choice):
    session, combat, hero, counter, headers, url, attack_body = pushing_battle
    human, observer = controller == 'human', choice != 'automatic'
    label = f'{controller}-{choice}'
    if directory := os.environ.get('C191_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    source, enemy = await configure(client, db_session, pushing_battle, combat_turn_intent, label,
                                    human=human, observer=observer)
    set_dice, rolls = recorded_dice
    set_dice(d20=[19, 1, 10], damage=[3] * 4)
    armed = await request(client, f'{label}-active-hit', url + '/attack-roll', headers,
                          {**attack_body, 'target_id': enemy, 'expected_turn_token': turn_token(combat)})
    assert armed['pending_maneuver']
    maneuver_body = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
                     'target_id': enemy, 'maneuver_distance_ft': 15,
                     'pending_reaction_id': armed['reaction_prompt']['pending_reaction_id']}
    chosen = await request(client, f'{label}-select-push', url + '/reaction', headers, maneuver_body)
    original_save = chosen['maneuver']['save_result']
    assert original_save['ability'] == 'str' and original_save['d20'] == original_save['total'] == 1
    assert original_save['dc'] == 15 and not original_save['success']
    parent_body = {'pending_attack_id': armed['pending_attack_id']}
    parent = await request(client, f'{label}-original-damage', url + '/damage-roll', headers, parent_body)
    assert parent['total_damage'] == 12 and parent['damage_roll']['rolls'] == [3, 3]
    released = parent
    release_body = None
    if human:
        assert parent['pending_pushing'] and parent['pending_movement']
        assert parent['maneuver_effect']['distance_ft'] == 5 and parent['target_state']['position'] == FIRST_SQUARE
        assert parent['target_state']['hp_current'] == 88
        assert parent['reaction_prompt']['trigger'] == 'readied_attack'
        assert parent['reaction_prompt']['reactor_character_id'] == source.id
        assert rolls == DICE[:5]
        assert await request(client, f'{label}-pre-release-exact-damage', url + '/damage-roll', headers, parent_body) == parent
        release_body = ready_choice(source, combat, parent['reaction_prompt'])
        released = await request(client, f'{label}-original-ready-release', url + '/reaction', headers, release_body)
    assert rolls == DICE
    key = f"damage:{parent_body['pending_attack_id']}"
    child_body = None
    child = None
    if observer:
        assert released.get('pending_counterspell') and released['pending_pushing'] and released['pending_movement']
        waiting = await stored(db_session, pushing_battle)
        waiting_summary = summarize(waiting, hero, source, counter, enemy, rolls)
        capture(f'{label}-waiting-state', waiting_summary)
        assert waiting_summary == {'hp': 88, 'enemy_slots': {'1st': 0}, 'shield': False,
            'position': FIRST_SQUARE, 'enemy_reaction_spent': True, 'ready_reaction_spent': True,
            'counter_reaction_spent': False, 'counter_slots': {'3rd': 1}, 'superiority_dice': 2,
            'primary_attacks': 1, 'dice': DICE}
        assert waiting['turn_index'] == 0
        waiting_root = await request(client, f'{label}-waiting-damage', url + '/damage-roll', headers, parent_body)
        assert waiting_root['pending_counterspell'] and waiting_root['pending_movement'] and waiting_root['pending_pushing']
        assert waiting_root['damage_roll'] == parent['damage_roll'] and waiting_root['total_damage'] == 12
        assert waiting_root['target_state']['hp_current'] == 88 and waiting_root['target_state']['position'] == FIRST_SQUARE
        assert waiting_root['maneuver_effect']['distance_ft'] == 5
        for index in range(2):
            assert await request(client, f'{label}-exact-waiting-damage-{index}', url + '/damage-roll',
                                 headers, parent_body) == waiting_root
        if release_body:
            assert await request(client, f'{label}-exact-waiting-ready', url + '/reaction', headers, release_body) == released
        board = await request(client, f'{label}-reload-waiting', url, headers)
        assert board['entities'][enemy]['hp_current'] == 88
        prompt = board['turn_states'][counter.id]['pending_spell_reaction']
        assert prompt['trigger'] == 'spell_cast' and prompt['caster_id'] == enemy and prompt['spell_level'] == 1
        child_body = counter_choice(counter, combat, prompt, choice, **({'spell_slot_level': 3} if choice == 'counterspell' else {}))
        await request(client, f'{label}-stale-prompt', url + '/reaction', headers,
                      {**child_body, 'pending_reaction_id': str(uuid4())}, status=409)
        await request(client, f'{label}-forged-target', url + '/reaction', headers,
                      {**child_body, 'target_id': str(uuid4())}, status=409)
        if label == 'human-counterspell':
            stranger = User(id=str(uuid4()), username=f'c191-{uuid4().hex[:10]}', password_hash='unused')
            db_session.add(stranger)
            await db_session.commit()
            outsider = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
            await request(client, f'{label}-outsider-child', url + '/reaction', outsider, child_body, status=403)
            await request(client, f'{label}-outsider-root', url + '/damage-roll', outsider, parent_body, status=403)
        assert await stored(db_session, pushing_battle) == waiting and rolls == DICE

        if choice == 'counterspell':
            state = read_gameplay_state(session)
            receipt = state.adjudication.combat_commands[key]
            original = receipt.fingerprint
            assert original and original != '0' * 64
            receipt.fingerprint = '0' * 64
            write_gameplay_state(session, state)
            await db_session.commit()
            corrupted = await stored(db_session, pushing_battle)
            await request(client, f'{label}-stale-saved-damage-receipt', url + '/reaction', headers, child_body, status=409)
            assert await stored(db_session, pushing_battle) == corrupted and rolls == DICE
            state = read_gameplay_state(session)
            state.adjudication.combat_commands[key].fingerprint = original
            write_gameplay_state(session, state)
            await db_session.commit()
        child = await request(client, f'{label}-actual-counter-child', url + '/reaction', headers, child_body)
        assert child['reaction_effect']['counterspelled'] is (choice == 'counterspell')
        assert not child['pending_movement'] and not child['pending_pushing'] and not child['pending_counterspell']
    else:
        assert not released.get('pending_counterspell') and not released['pending_movement'] and not released['pending_pushing']
    terminal = await request(client, f'{label}-terminal-original-damage', url + '/damage-roll', headers, parent_body)
    assert not terminal['pending_pushing'] and not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    assert terminal['damage_roll'] == parent['damage_roll'] and terminal['total_damage'] == 12
    hit = choice == 'counterspell'
    assert terminal['target_state']['hp_current'] == (83 if hit else 88)
    assert terminal['target_state']['position'] == DESTINATION
    effect = terminal['maneuver_effect']
    assert effect['save'] == original_save and effect['distance_ft'] == effect['requested_distance_ft'] == 15
    assert effect['from'] == {'x': 5, 'y': 6} and effect['to'] == DESTINATION
    assert effect['path'] == [FIRST_SQUARE, {'x': 5, 'y': 8}, DESTINATION]
    (ready,) = effect['ready_action_results']
    assert ready['actor_id'] == source.id and ready['turn_state']['reaction_used']
    roll = ready['attack_result']
    assert roll['d20'] == 10 and roll['attack_total'] == 17 and roll['hit'] is hit
    assert roll['target_ac'] == (15 if hit else 20) and ready['damage'] == (5 if hit else 0)
    shield = ready['reaction_effect']
    assert shield['caster_id'] == enemy and shield['slot_used'] == '1st' and shield['slot_level'] == 1
    assert shield['hit_blocked'] is not hit and shield['counterspelled'] is hit
    if hit:
        assert ready['damage_roll']['rolls'] == [3] and ready['damage_roll']['total'] == 5
        (fee,) = [event for event in shield['counterspell_events'] if event['kind'] == 'paid']
        assert fee['caster_id'] == counter.id and fee['slot_level'] == 3

    settled = await stored(db_session, pushing_battle)
    summary = summarize(settled, hero, source, counter, enemy, rolls)
    capture(f'{label}-terminal-state', summary)
    assert summary == {'hp': 83 if hit else 88, 'enemy_slots': {'1st': 0}, 'shield': not hit,
        'position': DESTINATION, 'enemy_reaction_spent': True, 'ready_reaction_spent': True,
        'counter_reaction_spent': hit, 'counter_slots': {'3rd': int(not hit)} if observer else {},
        'superiority_dice': 2, 'primary_attacks': 1, 'dice': DICE}
    assert settled['turn_index'] == 0 and not read_gameplay_state(session).adjudication.instant_counter_windows
    assert 'ready_action' not in settled['turns'][source.id]
    for index in range(2):
        assert await request(client, f'{label}-exact-terminal-damage-{index}', url + '/damage-roll',
                             headers, parent_body) == terminal
        if child_body:
            assert await request(client, f'{label}-exact-terminal-counter-{index}', url + '/reaction',
                                 headers, child_body) == child
    if release_body:
        completed = await request(client, f'{label}-terminal-ready', url + '/reaction', headers, release_body)
        assert not completed['pending_movement'] and not completed['pending_pushing']
        assert completed['maneuver_effect'] == effect
        assert await request(client, f'{label}-exact-terminal-ready', url + '/reaction', headers, release_body) == completed
    assert await stored(db_session, pushing_battle) == settled and rolls == DICE
