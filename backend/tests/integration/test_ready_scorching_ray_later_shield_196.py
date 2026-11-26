"""Shield can preserve an earlier unavoidable hit and block the next ray."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('caster_absent', [False, True], ids=['shield-blocks-ray', 'caster-absent'])
async def test_ready_scorching_ray_shield_uses_first_blockable_ray(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, caster_absent):
    session, caster, combat, headers, _, observer = shield_battle
    label = 'later-ray-absent' if caster_absent else 'later-ray'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots = {'2nd': 2}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(name='Moving Shield wizard', char_class='Wizard', level=5,
        equipment={}, class_resources={}, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': 1})
    enemies[0]['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[16, 10, 14], damage=[2, 3, 4, 5, 1, 6])
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2})
    await request(client, f'{label}-declare', url + '/ready-action', headers, declaration)
    for turn in (1, 2):
        ended = await request(client, f'{label}-turn-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'expected_turn_token': turn_token(combat), 'combat_id': combat.id}
    opening = await request(client, f'{label}-move', url + '/ai-turn', headers, ai)
    release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
    stage = await request(client, f'{label}-release', url + '/reaction', headers, release)
    assert stage.get('pending_counterspell') and stage.get('pending_movement')
    partial, = stage['movement_result']['ready_action_results']
    first, = partial['dice_detail']['rays']
    assert first['damage'] == 5 and first['attack_roll']['d20'] == 16
    assert partial['damage'] == 5 and partial['target_new_hp'] == 95
    assert partial['attack_result']['d20'] == 10 and partial['attack_result']['attack_total'] == 16
    await db_session.refresh(combat)
    await db_session.refresh(session)
    pending = combat.turn_states[caster.id]['pending_ready_spell_hit']['context']['pending']
    assert pending['ray_sequence']['index'] == 1
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert session.game_state['enemies'][0]['hp_current'] == 95
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert rolls == [(20, 16), (6, 2), (6, 3), (20, 10)]
    paused = await request(client, f'{label}-exact-wait', url + '/ai-turn', headers, ai)
    assert paused['ready_action_results'][0]['dice_detail']['rays'] == [first]

    if caster_absent:
        await mark_absent(db_session, session, combat, caster)
    decline = counter_choice(observer, combat, stage['reaction_prompt'], 'decline')
    done = await request(client, f'{label}-decline', url + '/reaction', headers, decline)
    assert not done['pending_counterspell'] and not done['pending_movement']
    terminal = await request(client, f'{label}-ai-finished', url + '/ai-turn', headers, ai)
    result, = terminal['ready_action_results']
    remaining = [] if caster_absent else [(10, 20, 0), (14, 20, 9)]
    assert [(ray['attack_roll']['d20'], ray['attack_roll']['target_ac'], ray['damage'])
            for ray in result['dice_detail']['rays']] == [(16, 15, 5), *remaining]
    assert result['dice_detail']['rays'][0] == first
    final_hp = 95 if caster_absent else 86
    assert result['damage'] == 100 - final_hp and result['target_new_hp'] == final_hp
    effect, = result['dice_detail']['enemy_shields']
    assert effect['ray_index'] == 2 and effect['hit_blocked'] is not caster_absent
    if caster_absent:
        assert effect['cancelled'] and result['dice_detail']['attack_roll']['d20'] == 10
    else:
        assert effect['new_ac'] == 20
    assert not result['dice_detail'].get('spell_blocked')
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(observer)
    assert session.game_state['enemies'][0]['hp_current'] == final_hp
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert not movement_frame(combat, 'target', 0)
    assert caster.spell_slots == {'2nd': 1} and caster.concentration is None
    assert observer.spell_slots == {'3rd': 1}
    assert await request(client, f'{label}-exact-decline', url + '/reaction', headers, decline) == done
    assert await request(client, f'{label}-ai-replay', url + '/ai-turn', headers, ai) == terminal
    additional_rolls = [] if caster_absent else [(20, 14), (6, 4), (6, 5)]
    assert rolls == [(20, 16), (6, 2), (6, 3), (20, 10), *additional_rolls]
    assert planner.await_count == 1
