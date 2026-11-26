"""A delegated ally's active Fire Bolt must pause for eligible enemy Shield."""
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [
    pytest.param(1, id='eligible-shield'),
    pytest.param(0, id='exhausted-control'),
])
async def test_delegated_fire_bolt_waits_for_enemy_shield_before_damage(
        client, db_session, shield_battle, recorded_dice, monkeypatch, slot):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'active-fire-bolt-slot-{slot}'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.equipment = {}
    caster.cantrips = ['Fire Bolt']
    caster.known_spells = caster.prepared_spells = ['Fire Bolt']
    caster.spell_slots = {'1st': 2}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.equipment, observer.spell_slots = {}, {'3rd': 1}
    set_character_control(session, observer, user_id=session.user_id)

    target = enemy_row('target', 'Fire Bolt Shield wizard', shield=True)
    target['spell_slots'] = {'1st': slot}
    session.game_state = {**session.game_state, 'enemies': [target]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 9, 'y': 8}}
    await db_session.commit()
    assert not is_ai_controlled(session, caster)
    url = f'/game/combat/{session.id}'
    controller_url = f'/game/sessions/{session.id}/characters/{caster.id}/controller'
    controller = await request(client, f'{label}-real-controller', controller_url, headers,
        {'kind': 'ai', 'policy': 'assist'})
    await db_session.refresh(session)
    assert controller['controller']['kind'] == 'ai' and is_ai_controlled(session, caster)
    assert not is_ai_controlled(session, observer)

    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火焰射线',
        'spell_level': 0, 'target_id': 'target', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', plan)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    rng, rolls = recorded_dice
    rng(d20=[10], damage=[2, 4])
    before = await saved(db_session, session, combat, caster, observer)
    assert before['caster_slots'] == {'1st': 2} and before['operator_slots'] == {'3rd': 1}
    assert before['enemies']['target']['hp_current'] == 100 and not rolls
    can_see_caster = resolve_counterspell_eligibility(reactor=observer, caster_id=caster.id, combat=combat)
    can_see_shield = resolve_counterspell_eligibility(reactor=observer, caster_id='target', combat=combat)
    assert can_see_caster['distance_ft'] == 65 and can_see_caster['reason'] == 'out_of_range'
    assert can_see_shield['distance_ft'] == 45 and can_see_shield['can_counterspell']
    eligible = enemy_shield_payment_choice(session, combat, before['enemies']['target'],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16})
    assert eligible == (('1st', 1) if slot else None)

    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    result = await request(client, f'{label}-real-ai-turn', url + '/ai-turn', headers, original)
    after = await saved(db_session, session, combat, caster, observer)
    target_after = after['enemies']['target']
    dice = result.get('dice_result') or {}
    attack = dice.get('attack') or result.get('attack_result') or {}
    facts = {'target_hp': target_after['hp_current'], 'npc_slots': target_after['spell_slots'],
        'defender_reaction_used': after['turn_states'].get('target', {}).get('reaction_used', False),
        'caster_slots': after['caster_slots'], 'observer_slots': after['operator_slots'],
        'action_used': after['turn_states'][caster.id]['action_used'], 'attack': attack,
        'damage': result['damage'], 'dice': rolls, 'turn_index': combat.current_turn_index,
        'next_turn_index': result['next_turn_index'], 'pending_counterspell': result.get('pending_counterspell', False),
        'pending_defense': result.get('pending_defense', False), 'action': result.get('action'),
        'initial_caster_range': can_see_caster, 'shield_caster_range': can_see_shield,
        'original_ai_request': original, 'eligible_slot': eligible, 'planner_calls': plan.await_count}
    capture(f'{label}-facts', facts)
    assert facts['action_used'] and after['caster_slots'] == {'1st': 2}
    assert after['operator_slots'] == {'3rd': 1} and plan.await_count == 1
    assert result['actor_id'] == caster.id and 'ai_spell_continuation' not in str(result)

    if slot:
        assert facts['pending_counterspell'] and facts['pending_defense'], facts
        assert facts['target_hp'] == 100 and facts['npc_slots'] == {'1st': 0}
        assert facts['defender_reaction_used'] and facts['turn_index'] == facts['next_turn_index'] == 0
        assert (result.get('reaction_prompt') or {}).get('caster_id') == 'target'
        assert rolls == [(20, 10)]
    else:
        assert not facts['pending_counterspell'] and not facts['pending_defense']
        assert facts['target_hp'] == 94 and facts['npc_slots'] == {'1st': 0}
        assert not facts['defender_reaction_used'] and facts['turn_index'] == facts['next_turn_index'] == 1
        assert [attack[key] for key in ('d20', 'attack_total', 'target_ac')] == [10, 16, 15]
        assert facts['damage'] == 6 and rolls == [(20, 10), (10, 2), (10, 4)]
        await request(client, f'{label}-old-turn-rejected', url + '/ai-turn', headers, original, status=409)
        assert after == await saved(db_session, session, combat, caster, observer) and plan.await_count == 1
