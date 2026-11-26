"""The real cast Counterspell decline follows the later Fire Bolt Shield receipt."""
from unittest.mock import AsyncMock

import pytest

from api.combat.schemas import ReactionRequest
from services.ai_counterspell_service import identity
from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_real_original_bolt_counterspell_decline_follows_npc_paid_shield(
        client, db_session, shield_battle, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    label = 'outer-fire'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.known_spells, caster.prepared_spells, caster.cantrips = [], [], ['Fire Bolt']
    caster.spell_slots = {'1st': 2}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)
    session.game_state = {**session.game_state, 'enemies': [enemy_row('target', 'Shield Wizard', shield=True)]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 16, 'y': 5},
                               'target': {'x': 9, 'y': 8}}
    await db_session.commit()
    assert not is_ai_controlled(session, caster)
    made_ai = await request(client, f'{label}-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert made_ai['controller']['kind'] == 'ai'
    for target, distance in ((caster.id,55),('target',35)):
        eligible = resolve_counterspell_eligibility(reactor=observer, caster_id=target, combat=combat)
        assert eligible['distance_ft'] == distance and eligible['can_counterspell']

    planner = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火焰射线',
        'spell_level': 0, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    rng, rolls = recorded_dice
    rng(d20=[10], damage=[2,4])
    url = f'/game/combat/{session.id}'
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    root_key = identity(str(combat.id), ai['expected_turn_token'])
    opened = await request(client, f'{label}-original-root', url+'/ai-turn', headers, ai)
    first = await saved(db_session, session, combat, caster, observer)
    assert opened['pending_counterspell'] and not opened.get('pending_defense')
    assert opened['reaction_prompt']['caster_id'] == caster.id and opened['reaction_prompt']['spell_level'] == 0
    assert first['enemies']['target']['hp_current'] == 100 and first['enemies']['target']['spell_slots'] == {'1st':1}
    assert first['turn_states'][caster.id]['action_used'] and not rolls
    assert first['caster_slots'] == {'1st':2} and first['operator_slots'] == {'3rd':1} and planner.await_count == 1

    initial_decline = counter_choice(observer, combat, opened['reaction_prompt'], 'decline')
    first_result = await request(client, f'{label}-true-initial-decline', url+'/reaction', headers, initial_decline)
    in_shield = await saved(db_session, session, combat, caster, observer)
    assert first_result['pending_counterspell'] and first_result['pending_defense']
    active = first_result['reaction_prompt']
    assert active['caster_id'] == 'target' and active['spell_level'] == 1
    assert active['pending_reaction_id'] != initial_decline['pending_reaction_id']
    assert in_shield['enemies']['target']['hp_current'] == 100 and in_shield['enemies']['target']['spell_slots'] == {'1st':0}
    assert in_shield['turn_states']['target']['reaction_used']
    assert in_shield['operator_slots'] == {'3rd':1} and rolls == [(20,10)]
    old_key = f"reaction:{initial_decline['pending_reaction_id']}"
    first_rec = combat_receipt(session, old_key)
    old_fingerprint = first_rec.fingerprint
    assert first_rec.actor_character_id == observer.id
    assert old_fingerprint == combat_command_fingerprint(reaction_command_payload(ReactionRequest(**initial_decline)))
    assert combat_receipt(session, root_key).fingerprint == combat_command_fingerprint(ai)
    assert await request(client, f'{label}-first-decline-at-shield', url+'/reaction',
                         headers, initial_decline) == first_result
    waiting = await request(client, f'{label}-root-at-shield', url+'/ai-turn', headers, ai)
    assert waiting['reaction_prompt']['pending_reaction_id'] == active['pending_reaction_id']
    shield_counter = counter_choice(observer, combat, active, 'counterspell', spell_slot_level=3)

    state = read_gameplay_state(session)
    state.adjudication.combat_commands[old_key].fingerprint = '0' * 64
    write_gameplay_state(session, state)
    await db_session.commit()
    stale = await saved(db_session, session, combat, caster, observer)
    await request(client, f'{label}-old-decline-fingerprint-mismatch', url+'/reaction',
                  headers, shield_counter, status=409)
    assert await saved(db_session, session, combat, caster, observer) == stale and rolls == [(20,10)]
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[old_key].fingerprint = old_fingerprint
    write_gameplay_state(session, state)
    await db_session.commit()

    result = await request(client, f'{label}-real-shield-counter', url+'/reaction', headers, shield_counter)
    assert result['reaction_effect']['caster_id'] == 'target' and result['reaction_effect']['counterspelled']
    done = await request(client, f'{label}-terminal-root', url+'/ai-turn', headers, ai)
    assert done['next_turn_index'] == 1 and done['damage'] == 6 and not done.get('pending_counterspell')
    assert done['dice_result']['attack']['d20'] == 10 and done['dice_result']['attack']['attack_total'] == 16
    final = await saved(db_session, session, combat, caster, observer)
    assert final['caster_slots'] == {'1st':2} and final['operator_slots'] == {'3rd':0}
    assert final['enemies']['target']['hp_current'] == 94 and final['enemies']['target']['spell_slots'] == {'1st':0}
    assert rolls == [(20,10),(10,2),(10,4)] and planner.await_count == 1
    capture(f'{label}-settled', {'hp':94,'caster_slots':final['caster_slots'],'observer_slots':final['operator_slots'],
        'target_slots':final['enemies']['target']['spell_slots'],'dice':rolls,'turn':combat.current_turn_index,
        'planner_calls':planner.await_count,'initial_choice_fingerprint':old_fingerprint})
    for title, route, body in (('ai','/ai-turn',ai),('initial','/reaction',initial_decline),('shield','/reaction',shield_counter)):
        exact = await request(client, f'{label}-{title}-terminal-repeat-0', url+route, headers, body)
        assert not exact.get('pending_counterspell') and exact['damage'] == 6 and exact['next_turn_index'] == 1
        assert exact['dice_result'] == done['dice_result']
        assert await request(client, f'{label}-{title}-terminal-repeat-1', url+route, headers, body) == exact
    assert await saved(db_session, session, combat, caster, observer) == final
