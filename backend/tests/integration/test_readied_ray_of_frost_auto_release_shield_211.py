"""A delegated Frost release opens Shield inside the original AI movement."""
from copy import deepcopy

import pytest

from api.combat.schemas import MoveRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.ray_of_frost_service import sources
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_delegated_readied_frost_opens_real_shield_on_original_ai_move(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    label = 'ordinary-frost-auto'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for wizard in (caster, observer):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores, wizard.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        wizard.equipment, wizard.class_resources = {}, {}
    caster.known_spells, caster.prepared_spells, caster.cantrips, caster.spell_slots = [], [], ['Ray of Frost'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.cantrips, observer.spell_slots = [], {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Shield Wizard', char_class='Wizard', level=5, ability_scores=scores,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1},
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None)
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 4])
    original_ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Ray of Frost', 'spell_level': 0})
    declared = await request(client, f'{label}-ready', url+'/ready-action', headers, original_ready)
    assert declared['turn_state']['action_used'] and not rolls
    for index in (1, 2):
        ended = await request(client, f'{label}-end-{index}', url+'/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    controlled = await request(client, f'{label}-real-controller',
        f'/game/sessions/{session.id}/characters/{caster.id}/controller', headers, {'kind': 'ai', 'policy': 'assist'})
    assert controlled['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    source_sight = resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)
    assert source_sight['distance_ft'] == 65 and not source_sight['can_counterspell']
    opened = await request(client, f'{label}-actual-ai-move', url+'/ai-turn', headers, ai)
    for row in (combat, caster, session):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    capture(f'{label}-observed', {'points': combat.entity_positions, 'hp': enemy['hp_current'],
        'slots': enemy['spell_slots'], 'rolls': rolls.copy(), 'pending_counterspell': bool(opened.get('pending_counterspell'))})
    assert opened.get('pending_counterspell') and opened['pending_movement'] and opened['pending_defense']
    assert opened['reaction_prompt']['caster_id'] == enemy_id and opened['reaction_prompt']['reactor_character_id'] == observer.id
    assert enemy['hp_current'] == 100 and enemy['spell_slots'] == {'1st': 0} and not sources(enemy)
    assert combat.entity_positions[enemy_id] == {'x': 7, 'y': 5} and combat.turn_states[enemy_id]['movement_used'] == 1
    assert caster.concentration is None and combat.turn_states[caster.id]['reaction_used'] and not caster.spell_slots
    assert rolls == [(20, 10)] and planner.await_count == 1
    assert await request(client, f'{label}-same-waiting-ai', url+'/ai-turn', headers, ai) == opened
    frame = combat.turn_states[caster.id][FRAME]
    assert frame['ready_action']['_ready_automatic_release'] is True and '_ready_release_origin' not in frame['ready_action']
    move = MoveRequest.model_validate(movement_frame(combat, enemy_id, 0)['request'])
    actual_move = combat_receipt(session, f'move:{move.request_id}')
    assert actual_move.actor_character_id == enemy_id and actual_move.fingerprint == combat_command_fingerprint(move_command_payload(move))
    assert not any(key.startswith('reaction:ready-trigger:') and rec.actor_character_id == caster.id
        for key, rec in read_gameplay_state(session).adjudication.combat_commands.items())

    counter = counter_choice(observer, combat, opened['reaction_prompt'], 'counterspell', spell_slot_level=3)
    settled = await request(client, f'{label}-actual-counter', url+'/reaction', headers, counter)
    assert settled['reaction_effect']['counterspelled'] and not settled.get('pending_movement')
    assert await request(client, f'{label}-same-counter', url+'/reaction', headers, counter) == settled
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = session.game_state['enemies'][0]
    slow, = sources(enemy)
    assert slow['caster_id'] == caster.id and enemy['hp_current'] == 93
    assert combat.entity_positions[enemy_id] == {'x': 6, 'y': 5} and rolls == [(20, 10), (8, 3), (8, 4)]
    terminal = await request(client, f'{label}-terminal-ai', url+'/ai-turn', headers, ai)
    assert terminal['next_turn_index'] == 0 and not terminal.get('pending_counterspell')
    assert await request(client, f'{label}-same-terminal-ai', url+'/ai-turn', headers, ai) == terminal
    assert await request(client, f'{label}-same-declaration', url+'/ready-action', headers, original_ready) == declared
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert not sources(session.game_state['enemies'][0]) and observer.spell_slots == {'3rd': 0}
    assert planner.await_count == 1 and rolls == [(20, 10), (8, 3), (8, 4)]
