"""Native ordinary movement into a held Scorching Ray must allow eligible NPC Shield."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_grid_service import chebyshev_distance
from services.combat_ready_spell_concentration_service import ready_spell_concentration_matches
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('controller, adjacent, slot', [
    pytest.param('human', False, 1, id='manual-ranged-paid-window'),
    pytest.param('ai', True, 1, id='delegated-adjacent-paid-window'),
    pytest.param('human', True, 0, id='manual-adjacent-exhausted-control'),
])
async def test_ready_scorching_ray_waits_at_first_eligible_enemy_shield(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, controller, adjacent, slot):
    session, caster, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
                                             'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2}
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
                 known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    # Observer is 55 or 60 ft from the defender's first moved square, and 65 ft from the original caster.
    # This avoids a Counterspell window on the original Ready declaration.
    caster_point = {'x': 6, 'y': 6} if adjacent else {'x': 5, 'y': 5}
    observer_point = {'x': 19 if adjacent else 18, 'y': 5}
    trigger_point = {'x': 7, 'y': 6 if adjacent else 5}
    combat.entity_positions = {**combat.entity_positions, caster.id: caster_point, observer.id: observer_point}
    await db_session.commit()

    label = f'{controller}-{"adjacent" if adjacent else "ranged"}-{slot}'
    rng, rolls = recorded_dice
    d20_queue = [16, 10, 18, 14, 19, 9] if adjacent else [10, 14, 9]
    rng(d20=d20_queue, damage=[2, 3, 4, 5, 1, 6])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        **({'trigger_match': 'enters_reach'} if adjacent else {})})
    declaration = await request(client, f'{label}-ready', url + '/ready-action', headers, ready)
    initial = await saved(db_session, session, combat, caster, observer)
    hold = initial['turns'][caster.id]['ready_action']
    assert declaration['turn_state']['action_used'] and not declaration['turn_state']['reaction_used']
    assert ready_spell_concentration_matches(hold, caster.concentration)
    assert initial['attacker_slots'] == {'2nd': 1} and initial['enemy']['hp_current'] == 100
    assert initial['enemy']['spell_slots'] == {'1st': slot} and not rolls
    assert chebyshev_distance(caster_point, initial['positions']['target']) == (2 if adjacent else 3)
    assert hold['trigger_match'] == ('enters_reach' if adjacent else 'any_movement')
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-turn-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    if controller == 'ai':
        handoff = await request(client, f'{label}-switch-controller',
                                f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                                headers, {'kind': 'ai', 'policy': 'assist'})
        assert handoff['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    assert ai['expected_turn_token'] == '1:2:target'
    # Probe the production side-effect-free Shield eligibility predicate at this actual turn and
    # against the first would-hit roll; the subsequent native path provides the actual attack data.
    expected_offer = ('1st', 1) if slot else None
    assert enemy_shield_payment_choice(session, combat, initial['enemy'],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == expected_offer
    start = await request(client, f'{label}-original-ai-dash', url + '/ai-turn', headers, ai)
    stage = start
    if controller == 'human':
        assert start['pending_movement'] and start['reaction_prompt']['trigger'] == 'readied_spell'
        assert start['reaction_prompt']['reactor_character_id'] == caster.id
        assert start['entity_positions']['target'] == trigger_point and not rolls
        release = ready_choice(caster, combat, start['reaction_prompt'], 'ready_spell')
        stage = await request(client, f'{label}-original-ready-release', url + '/reaction', headers, release)

    reached = await saved(db_session, session, combat, caster, observer)
    movement = stage.get('movement_result') or stage
    ready_result, = movement['ready_action_results']
    rays = (ready_result.get('dice_detail') or {}).get('rays', [])
    facts = {'caster_point': caster_point, 'trigger_point': trigger_point,
             'trigger_range_ft': chebyshev_distance(caster_point, trigger_point) * 5,
             'observer_to_trigger_ft': chebyshev_distance(observer_point, trigger_point) * 5,
             'npc_eligible_slot': expected_offer, 'enemy_hp': reached['enemy']['hp_current'],
             'enemy_slots': reached['enemy']['spell_slots'], 'enemy_reaction_used': reached['turns']['target']['reaction_used'],
             'enemy_position': reached['positions']['target'], 'caster_slots': reached['attacker_slots'],
             'observer_slots': reached['ally_slots'], 'movement_used': reached['turns']['target']['movement_used'],
             'movement_max': reached['turns']['target']['movement_max'], 'ready_damage': ready_result.get('damage'),
             'rays': rays, 'dice': rolls, 'pending_counterspell': stage.get('pending_counterspell', False),
             'pending_movement': stage.get('pending_movement', movement.get('pending_movement', False))}
    capture(f'{label}-observed', facts)
    assert reached['attacker_slots'] == {'2nd': 1} and caster.concentration is None
    assert reached['ally_slots'] == {'3rd': 1} and planner.await_count == 1

    if slot:
        assert facts['pending_counterspell'] and facts['pending_movement'], facts
        assert facts['enemy_hp'] == 100 and facts['enemy_slots'] == {'1st': 0}
        assert facts['enemy_position'] == trigger_point and facts['movement_used'] == 1
        assert rolls == [(20, value) for value in d20_queue[:2 if adjacent else 1]]
    else:
        assert not facts['pending_counterspell'] and not facts['pending_movement']
        assert facts['enemy_hp'] == 79 and facts['enemy_slots'] == {'1st': 0}
        assert facts['enemy_position'] == trigger_point and facts['movement_used'] == 1
        assert [(ray['index'], ray['target_id'], ray['damage']) for ray in rays] == [
            (1, 'target', 5), (2, 'target', 9), (3, 'target', 7)]
        assert [(ray['attack_roll']['d20'], ray['attack_roll']['attack_total'], ray['attack_roll']['target_ac'])
                for ray in rays] == [(10, 16, 15), (14, 20, 15), (9, 15, 15)]
        assert all(ray['attack_roll']['disadvantage'] and
                   'close range' in ray['attack_roll']['disadvantage_sources'] for ray in rays)
