"""A delegated holder focuses every Ready dart on the genuine Thunderwave mover."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('choice', ['immediate', 'decline', 'counterspell'])
async def test_thunderwave_auto_ready_missile_focus_preserves_the_actual_area_cast(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, choice):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Delegated Missile Wizard'
    hold.known_spells = hold.prepared_spells = ['Magic Missile']
    hold.cantrips, hold.spell_slots = [], {'1st': 1}
    watching, countered = choice != 'immediate', choice == 'counterspell'
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if watching else []
    observer.spell_slots = {'3rd': 1} if watching else {}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(char_class='Wizard', level=5, size='Medium', equipment={}, class_resources={},
        conditions=[], condition_durations={}, concentration=None,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, hold.id: {'x': 6, 'y': 4}, observer.id: {'x': 15, 'y': 17}}
    combat.turn_order = [*combat.turn_order, {'character_id': observer.id, 'name': observer.name},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    declare = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell', 'target_id': 'target',
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': 'Magic Missile', 'spell_level': 1})
    announced = await request(client, f'{choice}-native-ready', url+'/ready-action', headers, declare)
    assert announced['turn_state']['action_used'] and not announced['turn_state']['reaction_used']
    await db_session.refresh(hold)
    assert hold.spell_slots == {'1st': 0} and hold.concentration is not None
    ended = await request(client, f'{choice}-end-holder-turn', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    control = await request(client, f'{choice}-actual-controller', f'/game/sessions/{session.id}/characters/{hold.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    await db_session.refresh(combat)

    rng, rolls = recorded_dice
    rng(d20=[20, 1], damage=[5, 7, 3])
    wave_dice = [(20, 20), (20, 1), (8, 5), (8, 7)]
    raw = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()), 'area_face_offset_ft': 5}
    proposal = await request(client, f'{choice}-spell-roll', url+'/spell-roll', headers, raw)
    confirm = {'pending_spell_id': proposal['pending_spell_id']}
    first = await request(client, f'{choice}-original-confirm', url+'/spell-confirm', headers, confirm)
    opening = await saved(db_session, push_battle)
    await db_session.refresh(hold)
    assert hold.concentration is None and hold.spell_slots == {'1st': 0}
    assert not combat.turn_states[hold.id].get('pending_ready_trigger') and combat.turn_states[hold.id]['reaction_used']
    capture(f'{choice}-automatic-opening-facts', {'hp': opening['game']['enemies'][0]['hp_current'],
        'position': opening['positions']['target'], 'enemy_slots': opening['game']['enemies'][0]['spell_slots'],
        'pending_counterspell': first.get('pending_counterspell'), 'dice': rolls.copy()})
    assert rolls == wave_dice
    assert opening['game']['enemies'][0]['hp_current'] == 88 and opening['game']['enemies'][0]['spell_slots'] == {'1st': 0}

    if watching:
        assert first['pending_counterspell'] and first['pending_movement'] and first['pending_defense']
        assert opening['positions']['target'] == {'x': 4, 'y': 5}
        frozen = combat.turn_states[hold.id][FRAME]
        assert frozen['ready_action']['_ready_automatic_release'] is True
        assert '_ready_release_origin' not in frozen['ready_action']
        pending = frozen['context']['pending']['missile_sequence']
        assert pending['phase'] == 'shields' and pending['darts'] == ['target'] * 3
        assert not pending.get('shared_damage')
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        assert not any(row['key'].startswith('reaction:ready-trigger:') for row in window.cast_state['movement_receipts'])
        assert await request(client, f'{choice}-waiting-confirm-replay', url+'/spell-confirm', headers, confirm) == first
        answer = counter_choice(observer, combat, first['reaction_prompt'], choice)
        reply = await request(client, f'{choice}-actual-response', url+'/reaction', headers, answer)
        assert not reply.get('pending_counterspell') and not reply.get('pending_movement')
        assert reply['reaction_effect']['counterspelled'] is countered
        assert await request(client, f'{choice}-exact-response-replay', url+'/reaction', headers, answer) == reply
    else:
        assert not first.get('pending_counterspell') and not first.get('pending_movement')

    final = await request(client, f'{choice}-final-confirm', url+'/spell-confirm', headers, confirm)
    assert await request(client, f'{choice}-exact-confirm-replay', url+'/spell-confirm', headers, confirm) == final
    assert await request(client, f'{choice}-exact-proposal-replay', url+'/spell-roll', headers, raw) == proposal
    target = wave_facts(final, sentinel)
    push = target['forced_movement']
    ready, = push['ready_action_results']
    assert target['damage'] == 12 and push['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}]
    assert ready['actor_id'] == hold.id and ready['target_id'] == 'target' and not ready.get('attack_result')
    assert ready['damage'] == (12 if countered else 0)
    detail = ready['dice_detail']
    assert [dart['target_id'] for dart in detail['missiles']] == ['target'] * 3
    assert [dart['damage'] for dart in detail['missiles']] == [4 if countered else 0] * 3
    assert ready['reaction_effect']['hit_blocked'] is not countered
    assert (detail.get('base_roll') or {}).get('rolls') == ([3] if countered else None)
    end = await saved(db_session, push_battle)
    await db_session.refresh(observer)
    assert end['positions']['target'] == {'x': 5, 'y': 5} and end['sentinel_hp'] == 94
    assert end['game']['enemies'][0]['hp_current'] == (76 if countered else 88)
    assert end['game']['enemies'][0]['spell_slots'] == {'1st': 0} and end['caster_slots'] == {'1st': 2}
    assert observer.spell_slots == ({'3rd': int(not countered)} if watching else {})
    assert rolls == wave_dice + ([(4, 3)] if countered else [])
    assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == hold.id
        for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
