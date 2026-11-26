"""Legacy and sequential Ray holds keep their original movement behavior."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['legacy', 'sequential'])
async def test_ready_ray_mover_keeps_older_and_nonfocused_contracts(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, caster, combat, headers, _, observer = shield_battle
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
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    enemies[0]['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 18, 'y': 5}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[14 if mode == 'sequential' else 10, 14, 9], damage=[2, 3, 4, 5, 1, 6])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': 'sequential' if mode == 'sequential' else 'planned'})
    await request(client, f'{mode}-ready', url + '/ready-action', headers, ready)
    if mode == 'legacy':
        await db_session.refresh(combat)
        turn_states = deepcopy(combat.turn_states)
        turn_states[caster.id]['ready_action'].pop('ready_declaration_origin', None)
        combat.turn_states = turn_states
        await db_session.commit()
    for turn in (1, 2):
        ended = await request(client, f'{mode}-end-{turn}', url + '/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, f'{mode}-ai', url + '/ai-turn', headers, ai)
    assert opening['reaction_prompt']['trigger'] == 'readied_spell' and not rolls
    if mode == 'legacy':
        await request(client, f'{mode}-waiting-legacy-ai', url + '/ai-turn', headers, ai, status=409)
    else:
        assert await request(client, f'{mode}-opening-replay', url + '/ai-turn', headers, ai) == opening
    await db_session.refresh(session)
    origin = combat_receipt(session, f"ai-enemy-ready-spell-origin:{ai['combat_id']}:{ai['expected_turn_token']}")
    assert (origin is None) == (mode == 'legacy')
    release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
    result = await request(client, f'{mode}-release', url + '/reaction', headers, release)
    assert not result.get('pending_counterspell')
    if mode == 'sequential':
        prompt = result['reaction_prompt']
        assert result['pending_movement'] and prompt['trigger'] == 'ray_target_choice'
        assert prompt['ray_progress'] == {'current': 2, 'total': 3}
        waiting = await request(client, f'{mode}-chooser-replay', url + '/ai-turn', headers, ai)
        assert waiting['pending_movement'] and not waiting['pending_counterspell']
        assert waiting['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
        assert await request(client, f'{mode}-chooser-replay-exact', url + '/ai-turn', headers, ai) == waiting
        assert rolls == [(20, 14), (6, 2), (6, 3)]
        stopped = await request(client, f'{mode}-stop', url + '/reaction', headers,
            pick_ray(caster, combat, prompt, 'decline'))
        assert not stopped['pending_movement']
    else:
        assert not result['pending_movement']
        assert rolls == [(20, 10), (6, 2), (6, 3), (20, 14), (6, 4), (6, 5), (20, 9), (6, 1), (6, 6)]
    finished = await request(client, f'{mode}-finished-ai', url + '/ai-turn', headers, ai)
    assert finished['entity_positions']['target'] == {'x': 6, 'y': 5}
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (95 if mode == 'sequential' else 79)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert planner.await_count == 1
