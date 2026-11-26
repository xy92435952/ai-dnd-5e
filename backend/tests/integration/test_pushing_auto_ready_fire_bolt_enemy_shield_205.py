"""A delegated holder releases on a real active Pushing Attack without a fake child."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_pushing_enemy_ready_shield_counters_191 import stored
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('choice', ['immediate', 'decline', 'counterspell'])
async def test_delegated_readied_fire_bolt_uses_the_actual_pushing_parent(
        client, db_session, pushing_battle, combat_turn_intent, recorded_dice, choice):
    session, combat, hero, observer, headers, url, attack_body = pushing_battle
    watching, countered = choice != 'immediate', choice == 'counterspell'
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(name='Pushed Shield Wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, size='Medium',
        conditions=[], condition_durations={}, concentration=None)
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (holder, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores = {**character.ability_scores, 'int': 16}
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    holder.known_spells, holder.prepared_spells, holder.cantrips, holder.spell_slots = [], [], ['Fire Bolt'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if watching else []
    observer.spell_slots = {'3rd': 1} if watching else {}
    target_id = enemy['id']
    combat.entity_positions = {**combat.entity_positions, target_id: {'x': 5, 'y': 6},
        observer.id: {'x': 15, 'y': 19}, holder.id: {'x': 7, 'y': 6}}
    combat.grid_data = {}
    combat.turn_order = [*combat.turn_order, {'character_id': holder.id, 'name': holder.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': target_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    declared = await request(client, f'{choice}-real-ready-declaration', url+'/ready-action', headers, declaration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    ended = await request(client, f'{choice}-end-holder-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    controlled = await request(client, f'{choice}-real-controller', f'/game/sessions/{session.id}/characters/{holder.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert controlled['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10], damage=[3, 3, 3, 3, 4])
    paid_rolls = [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3), (20, 10)]
    attack = await request(client, f'{choice}-original-attack', url+'/attack-roll', headers,
        {**attack_body, 'target_id': target_id, 'expected_turn_token': turn_token(combat)})
    push = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': target_id, 'maneuver_distance_ft': 15, 'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id']}
    selected = await request(client, f'{choice}-real-push-choice', url+'/reaction', headers, push)
    assert selected['maneuver']['save_result']['d20'] == 1
    paid = {'pending_attack_id': attack['pending_attack_id']}
    first = await request(client, f'{choice}-original-damage', url+'/damage-roll', headers, paid)
    opening = await stored(db_session, pushing_battle)
    await db_session.refresh(holder)
    assert first['total_damage'] == 12 and holder.concentration is None
    assert opening['turns'][holder.id]['reaction_used'] and not opening['turns'][holder.id].get('pending_ready_trigger')
    capture(f'{choice}-auto-observed', {'hp': opening['state']['enemies'][0]['hp_current'],
        'enemy_slots': opening['state']['enemies'][0]['spell_slots'], 'position': opening['positions'][target_id],
        'pending_counterspell': first.get('pending_counterspell'), 'dice': rolls.copy()})
    assert opening['state']['enemies'][0]['hp_current'] == 88 and opening['state']['enemies'][0]['spell_slots'] == {'1st': 0}
    assert rolls == paid_rolls
    if watching:
        assert first['pending_pushing'] and first['pending_movement'] and first['pending_counterspell']
        assert opening['positions'][target_id] == {'x': 5, 'y': 7}
        ready = opening['turns'][holder.id][FRAME]['ready_action']
        assert ready['_ready_automatic_release'] is True and '_ready_release_origin' not in ready
        assert movement_frame(combat, target_id, 0)['source']['pending_attack_id'] == paid['pending_attack_id']
        assert await request(client, f'{choice}-exact-wait-damage', url+'/damage-roll', headers, paid) == first
        reaction = counter_choice(observer, combat, first['reaction_prompt'], choice)
        answer = await request(client, f'{choice}-actual-counter-choice', url+'/reaction', headers, reaction)
        assert answer['reaction_effect']['counterspelled'] is countered
        assert not answer.get('pending_counterspell') and not answer.get('pending_movement')
        assert await request(client, f'{choice}-exact-counter-choice', url+'/reaction', headers, reaction) == answer
    else:
        assert not first.get('pending_pushing') and not first.get('pending_movement')

    final = await request(client, f'{choice}-terminal-damage', url+'/damage-roll', headers, paid)
    assert await request(client, f'{choice}-exact-terminal-damage', url+'/damage-roll', headers, paid) == final
    assert final['total_damage'] == 12 and not final.get('pending_movement') and not final.get('pending_pushing')
    pushed = final['maneuver_effect']
    bolt, = pushed['ready_action_results']
    assert bolt['attack_result']['d20'] == 10 and bolt['attack_result']['target_ac'] == (15 if countered else 20)
    assert bolt['damage'] == (7 if countered else 0) and pushed['distance_ft'] == 15
    settled = await stored(db_session, pushing_battle)
    assert settled['positions'][target_id] == {'x': 5, 'y': 9} and movement_frame(combat, target_id, 0) is None
    assert settled['state']['enemies'][0]['hp_current'] == (81 if countered else 88)
    assert settled['hero_resources']['superiority_dice_remaining'] == 2 and settled['turns'][hero.id]['attacks_made'] == 1
    assert settled['caster_slots'] == ({'3rd': int(not countered)} if watching else {})
    assert rolls == paid_rolls + ([(10, 3), (10, 4)] if countered else [])
    assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == holder.id
        for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
