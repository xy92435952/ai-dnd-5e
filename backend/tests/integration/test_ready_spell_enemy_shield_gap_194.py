"""A genuine Ready Fire Bolt release must let the moving NPC cast Shield."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('controller', ['human', 'ai'])
async def test_ready_fire_bolt_waits_for_enemy_shield_before_damage(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, controller):
    session, caster, combat, headers, _, observer = shield_battle
    url, ai, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
                                              'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment, caster.cantrips = {}, ['Fire Bolt']
    caster.known_spells, caster.prepared_spells = [], []
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.equipment = {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy.update(name='Moving Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
                 ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                 known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    # 65 feet from the initial Ready caster, 55 feet from Shield on the first moved square.
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 4])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    declaration = await request(client, f'{controller}-real-ready-fire-bolt', url + '/ready-action', headers, ready)
    initial = await saved(db_session, session, combat, caster, observer)
    hold = initial['turns'][caster.id]['ready_action']
    assert declaration['turn_state']['action_used'] and not declaration['turn_state']['reaction_used']
    assert hold['action_type'] == 'spell' and ready_spell_concentration_matches(hold, caster.concentration)
    assert initial['enemy']['hp_current'] == 100 and initial['enemy']['spell_slots'] == {'1st': 1}
    assert rolls == []
    for turn in (1, 2):
        ended = await request(client, f'{controller}-end-turn-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    if controller == 'ai':
        handed = await request(client, 'ai-actual-controller-handoff',
                               f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                               headers, {'kind': 'ai', 'policy': 'assist'})
        assert handed['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    assert ai['expected_turn_token'] == '1:2:target'
    root = await request(client, f'{controller}-original-ai-dash', url + '/ai-turn', headers, ai)
    stage = root
    if controller == 'human':
        assert root['pending_movement'] and root['reaction_prompt']['trigger'] == 'readied_spell'
        assert root['reaction_prompt']['reactor_character_id'] == caster.id
        assert root['entity_positions']['target'] == {'x': 7, 'y': 5}
        assert not rolls
        release = ready_choice(caster, combat, root['reaction_prompt'], 'ready_spell')
        stage = await request(client, 'human-original-ready-spell-release', url + '/reaction', headers, release)

    reached = await saved(db_session, session, combat, caster, observer)
    movement = stage.get('movement_result') or stage
    result, = movement['ready_action_results']
    assert result['attack_result']['d20'] == 10 and result['attack_result']['attack_total'] == 16
    assert reached['attacker_slots'] == initial['attacker_slots']
    assert caster.concentration is None and planner.await_count == 1
    facts = {'enemy_hp': reached['enemy']['hp_current'], 'enemy_slots': reached['enemy']['spell_slots'],
             'enemy_position': reached['positions']['target'], 'caster_slots': reached['attacker_slots'],
             'observer_slots': reached['ally_slots'], 'movement_used': reached['turns']['target']['movement_used'],
             'movement_max': reached['turns']['target']['movement_max'], 'action_used': reached['turns']['target']['action_used'],
             'ready_total': result['attack_result']['attack_total'], 'ready_damage': result.get('damage', 0), 'dice': rolls}
    capture(f'{controller}-observed', facts)
    assert stage.get('pending_counterspell') and stage['pending_movement'], facts
    assert reached['enemy']['hp_current'] == 100 and reached['enemy']['spell_slots'] == {'1st': 0}
    assert reached['positions']['target'] == {'x': 7, 'y': 5} and rolls == [(20, 10)]
