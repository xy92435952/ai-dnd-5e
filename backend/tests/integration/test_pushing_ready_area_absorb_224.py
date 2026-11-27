"""A real Pushing Attack and its held Ice Storm preserve distinct participants."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.combat.schemas import ReactionRequest, ReadyActionRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_ice_storm_152_acceptance import assert_public
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_pushing_enemy_ready_shield_counters_191 import stored
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['absorbs-after-decline', 'exhausted'])
async def test_active_pushing_keeps_original_weapon_and_area_spell_receipts(
        client, db_session, pushing_battle, combat_turn_intent, recorded_dice, monkeypatch, slot):
    if directory := os.environ.get('B224_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, combat, hero, observer, headers, url, attack_body = pushing_battle
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    hold.char_class, hold.subclass, hold.level, hold.name = 'Wizard', None, 9, 'Ice Storm holder'
    hold.derived = calc_derived('Wizard', 9, hold.ability_scores)
    hold.known_spells = hold.prepared_spells = ['Ice Storm']
    hold.spell_slots, hold.equipment, hold.class_resources = {'4th': 1}, {'gear': ['Dust', 'Water']}, {}
    observer.char_class, observer.subclass, observer.level = 'Wizard', None, 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment, observer.class_resources = {'3rd': 1}, {}, {}
    enemies = deepcopy(session.game_state['enemies'])
    moving = enemies[0]
    moved_id = moving['id']
    moving.update(ability_scores={'str': 10, 'dex': 10, 'con': 10}, size='Medium')
    moving['derived']['ac'] = 15
    enemies.append({**deepcopy(moving), 'id': 'sentry', 'name': 'Cold sentry', 'char_class': 'Wizard',
        'level': 5, 'equipment': {}, 'class_resources': {}, 'conditions': [], 'condition_durations': {},
        'known_spells': ['Absorb Elements'], 'prepared_spells': ['Absorb Elements'], 'spell_slots': {'1st': slot}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, moved_id: {'x': 5, 'y': 6},
        observer.id: {'x': 15, 'y': 19}, hold.id: {'x': 6, 'y': 4}, 'sentry': {'x': 11, 'y': 9}}
    combat.grid_data = {}
    combat.turn_order = [*combat.turn_order, {'character_id': 'sentry', 'name': 'Cold sentry', 'is_enemy': True},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    async def native(label, route, body):
        result = await request(client, f'pushing-ice-{slot}-{label}', url + route, headers, body)
        assert_public(result)
        return result

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 20, 1], damage=[3, 3, 3, 4, 4, 3, 3, 3, 3])
    weapon_dice = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3)]
    all_dice = [*weapon_dice, (20, 20), (20, 1), (8, 4), (8, 4), (6, 3), (6, 3), (6, 3), (6, 3)]
    declare = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': moved_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Ice Storm', 'spell_level': 4, 'aoe_center': '8_9'})
    held = await native('actual-declaration', '/ready-action', declare)
    assert held['remaining_slots'] == {'4th': 0} and not rolls
    ended = await native('end-holder-turn', '/end-turn', await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    await db_session.refresh(combat)
    armed = await native('active-weapon-roll', '/attack-roll',
        {**attack_body, 'target_id': moved_id, 'expected_turn_token': turn_token(combat)})
    assert armed['pending_maneuver']
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': moved_id, 'maneuver_distance_ft': 15,
        'pending_reaction_id': armed['reaction_prompt']['pending_reaction_id']}
    selected = await native('native-pushing-choice', '/reaction', maneuver)
    assert selected['maneuver']['save_result']['d20'] == 1 and not selected['maneuver']['save_result']['success']
    damage = {'pending_attack_id': armed['pending_attack_id']}
    opened = await native('paid-weapon-damage', '/damage-roll', damage)
    assert opened['total_damage'] == 12 and opened['pending_pushing'] and opened['pending_movement']
    assert opened['reaction_prompt']['trigger'] == 'readied_spell' and rolls == weapon_dice
    first = await stored(db_session, pushing_battle)
    assert first['positions'][moved_id] == {'x': 5, 'y': 7}
    assert first['state']['enemies'][0]['hp_current'] == 88 and first['state']['enemies'][1]['hp_current'] == 100
    frame = movement_frame(combat, moved_id, 0)
    assert frame['kind'] == 'pushing' and frame['source']['owner_id'] == hero.id
    assert frame['source']['pending_attack_id'] == damage['pending_attack_id']
    release = ready_choice(hold, combat, opened['reaction_prompt'], 'ready_spell')
    released = await native('native-release', '/reaction', release)
    staged = await stored(db_session, pushing_battle)
    await db_session.refresh(hold)
    assert hold.concentration is None and hold.spell_slots == {'4th': 0}
    assert staged['state']['enemies'][1]['spell_slots'] == {'1st': 0}
    assert staged['turns'][hold.id]['reaction_used'] and rolls == all_dice
    origins = [(f"ready:{declare['request_id']}", hold.id, ReadyActionRequest(**declare).model_dump(exclude_none=True)),
        (f"damage:{damage['pending_attack_id']}", hero.id, damage),
        (f"reaction:{maneuver['pending_reaction_id']}", hero.id, reaction_command_payload(ReactionRequest(**maneuver))),
        (f"reaction:{release['pending_reaction_id']}", hold.id, reaction_command_payload(ReactionRequest(**release)))]
    for key, actor_id, payload in origins:
        receipt = combat_receipt(session, key)
        assert receipt.actor_character_id == actor_id and receipt.fingerprint == combat_command_fingerprint(payload)

    if slot:
        assert released['pending_counterspell'] and released['pending_movement'] and released['pending_pushing']
        assert staged['positions'][moved_id] == {'x': 5, 'y': 7}
        assert staged['state']['enemies'][0]['hp_current'] == 88 and staged['state']['enemies'][1]['hp_current'] == 100
        held_frame = staged['turns'][hold.id][FRAME]
        assert held_frame['target_id'] == moved_id
        assert held_frame['context']['pending']['area_sequence']['shared_damage']['raw'] == 20
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'sentry' and window.cast_state['movement_owner_id'] == moved_id
        assert {row['key'] for row in window.cast_state['movement_receipts']} >= {row[0] for row in origins[1:]}
        assert await native('exact-waiting-release', '/reaction', release) == released
        waiting = await native('exact-waiting-damage', '/damage-roll', damage)
        assert waiting['pending_counterspell'] and waiting['total_damage'] == 12
        choice = counter_choice(observer, combat, released['reaction_prompt'], 'decline')
        child = await native('decline', '/reaction', choice)
        assert not child.get('pending_counterspell') and not child.get('pending_pushing')
        assert await native('exact-decline', '/reaction', choice) == child
    else:
        assert not released.get('pending_counterspell') and not released.get('pending_pushing')

    final = await native('terminal-damage', '/damage-roll', damage)
    assert final['total_damage'] == 12 and not final.get('pending_movement') and not final.get('pending_pushing')
    push = final['maneuver_effect']
    assert push['distance_ft'] == 15 and push['path'] == [{'x': 5, 'y': y} for y in (7, 8, 9)]
    ready, = push['ready_action_results']
    results = {row['target_id']: row for row in ready['target_results']}
    sentry_damage = 14 if slot else 20
    assert list(results) == [moved_id, 'sentry']
    assert (results[moved_id]['damage'], results['sentry']['damage']) == (10, sentry_damage)
    assert (results[moved_id]['save']['d20'], results['sentry']['save']['d20']) == (20, 1)
    assert [(row['damage_type'], row['damage']) for row in results['sentry']['damage_components']] == [
        ('bludgeoning', 8), ('cold', sentry_damage - 8)]
    if slot:
        absorbed, = ready['dice_detail']['enemy_absorptions']
        assert absorbed['reactor_id'] == 'sentry' and absorbed['reduced_damage'] == sentry_damage
    else:
        assert not ready['dice_detail'].get('enemy_absorptions')
    done = await stored(db_session, pushing_battle)
    assert done['positions'][moved_id] == {'x': 5, 'y': 9} and done['positions']['sentry'] == {'x': 11, 'y': 9}
    assert done['state']['enemies'][0]['hp_current'] == 78
    assert done['state']['enemies'][1]['hp_current'] == 100 - sentry_damage
    assert done['hero_resources']['superiority_dice_remaining'] == 2 and done['turns'][hero.id]['attacks_made'] == 1
    assert done['caster_slots'] == {'3rd': 1} and rolls == all_dice
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await native('exact-terminal-damage', '/damage-roll', damage) == final
    original_release = await native('terminal-release', '/reaction', release)
    assert await native('exact-terminal-release', '/reaction', release) == original_release
    assert await stored(db_session, pushing_battle) == done and rolls == all_dice
