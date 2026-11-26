"""Native delegated spell casts against an actual prepared enemy Shield caster."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('spell_name,spell_label,cantrip', [
    pytest.param('Magic Missile', 'missile', False, id='magic-missile'),
    pytest.param('Fire Bolt', 'fire-bolt', True, id='fire-bolt'),
])
@pytest.mark.parametrize('slot', [pytest.param(1, id='eligible'), pytest.param(0, id='exhausted')])
async def test_active_delegated_spell_allows_enemy_shield_before_damage(
        client, db_session, shield_battle, recorded_dice, monkeypatch, spell_name, spell_label, cantrip, slot):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'{spell_label}-shield-slot-{slot}'
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = [] if cantrip else [spell_name]
    caster.cantrips = [spell_name] if cantrip else []
    caster.spell_slots, caster.equipment = {'1st': 2}, {}
    observer.char_class, observer.level = 'Wizard', 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment = {'3rd': 1}, {}
    set_character_control(session, observer, user_id=session.user_id)
    enemy_id = 'target'
    enemy = enemy_row(enemy_id, 'Prepared Shield Wizard', shield=True)
    enemy['spell_slots'] = {'1st': slot}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        enemy_id: {'x': 9, 'y': 8}}
    await db_session.commit()

    assert not is_ai_controlled(session, caster)
    url = f'/game/combat/{session.id}'
    controller = await request(client, f'{label}-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
                               headers, {'kind': 'ai', 'policy': 'assist'})
    assert controller['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    assert is_ai_controlled(session, caster) and not is_ai_controlled(session, observer)

    chosen = []

    async def choose(messages):
        options = next(line for line in messages[-1].content.splitlines() if line.startswith('本轮候选行动'))
        options = json.loads(options.partition('：')[2])
        option, = [row for row in options if row['action_type'] == 'spell' and row['target_id'] == enemy_id]
        chosen.append(option)
        return SimpleNamespace(content=json.dumps({'option_id': option['option_id']}))

    planner = AsyncMock(side_effect=choose)
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: SimpleNamespace(ainvoke=planner))
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    set_dice, rolls = recorded_dice
    set_dice(d20=[10] if cantrip else [], damage=[3, 6] if cantrip else [3])
    original = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    attack = {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16} if cantrip else None
    legal = enemy_shield_payment_choice(session, combat, enemy, attack, magic_missile=not cantrip)
    assert legal == (('1st', 1) if slot else None)
    response = await request(client, f'{label}-original-turn', url + '/ai-turn', headers, original)
    final = await saved(db_session, session, combat, caster, observer)
    dice = (response.get('dice_result') or {}).get('dice') or {}
    facts = {'spell': spell_name, 'candidate': chosen, 'plan_calls': planner.await_count,
        'npc_hp': final['enemies'][enemy_id]['hp_current'], 'npc_slots': final['enemies'][enemy_id]['spell_slots'],
        'npc_reaction_used': final['turn_states'].get(enemy_id, {}).get('reaction_used', False),
        'caster_action_used': final['turn_states'][caster.id]['action_used'],
        'caster_slots': final['caster_slots'], 'observer_slots': final['operator_slots'],
        'current_turn_index': combat.current_turn_index, 'pending_counterspell': response.get('pending_counterspell'),
        'pending_defense': response.get('pending_defense'), 'rolls': rolls, 'dice': dice, 'eligible_payment': legal}
    capture(f'{label}-observed', facts)
    assert len(chosen) == planner.await_count == 1 and chosen[0]['spell_level'] == int(not cantrip)
    assert facts['caster_action_used'] and facts['caster_slots'] == {'1st': 2 if cantrip else 1}
    assert response['actor_id'] == caster.id and facts['observer_slots'] == {'3rd': 1}
    assert 'missile_sequence' not in str(response) and 'single_damage' not in str(response)

    if slot:
        assert facts['pending_counterspell'] and facts['pending_defense'], facts
        assert facts['npc_hp'] == 100 and facts['npc_slots'] == {'1st': 0} and facts['npc_reaction_used']
        assert facts['current_turn_index'] == 0 and rolls == ([(20, 10)] if cantrip else [])
        assert await request(client, f'{label}-exact-pause', url + '/ai-turn', headers, original) == response
    else:
        assert not facts['pending_counterspell'] and not facts['pending_defense']
        assert facts['npc_hp'] == (91 if cantrip else 88) and facts['current_turn_index'] == 1
        assert rolls == ([(20, 10), (10, 3), (10, 6)] if cantrip else [(4, 3)])
        if not cantrip:
            assert [dart['target_id'] for dart in dice['missiles']] == [enemy_id] * 3
            assert [dart['damage'] for dart in dice['missiles']] == [4] * 3
