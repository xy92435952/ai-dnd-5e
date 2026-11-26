"""A real AI command owns its terminal receipt when enemy Shield is immediate."""
from unittest.mock import AsyncMock

import pytest

from services.ai_counterspell_service import identity
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_enemy_spell_shield_counters_188 import enemy_row, saved
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_automatic_enemy_shield_returns_the_same_terminal_ai_turn_on_retry(
        client, db_session, shield_battle, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Scorching Ray']
    caster.spell_slots, caster.equipment = {'2nd': 2}, {}
    observer.known_spells = observer.prepared_spells = []
    observer.spell_slots = {}
    first = enemy_row('target', 'First target', shield=False)
    second = enemy_row('second', 'Shield defender', shield=True)
    session.game_state = {**session.game_state, 'enemies': [first, second]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, observer.id: {'x': 18, 'y': 5},
        'target': {'x': 7, 'y': 5}, 'second': {'x': 9, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'second', 'name': second['name'], 'is_enemy': True}]
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    await request(client, 'b199-controller', f'/game/sessions/{session.id}/characters/{caster.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    planner = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线', 'spell_level': 2,
        'target_id': 'target', '_ray_targets': ['target', 'second', 'target'], '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    set_dice, rolls = recorded_dice
    set_dice(d20=[14, 10, 14], damage=[2, 3, 3, 4])
    await db_session.refresh(combat)
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    finished = await request(client, 'b199-original-ai', url + '/ai-turn', headers, command)
    after = await saved(db_session, session, combat, caster, observer)
    assert not finished.get('pending_counterspell') and not finished.get('reaction_prompt')
    assert finished['next_turn_index'] == combat.current_turn_index == 1
    assert after['caster_slots'] == {'2nd': 1} and after['turn_states'][caster.id]['action_used']
    assert {key: enemy['hp_current'] for key, enemy in after['enemies'].items()} == {'target': 88, 'second': 100}
    assert after['enemies']['second']['spell_slots'] == {'1st': 0}
    assert after['turn_states']['second']['reaction_used']
    details = finished['dice_result']['dice']
    shield, = details['enemy_shields']
    assert shield['ray_index'] == 2 and shield['hit_blocked']
    assert [ray['damage'] for ray in details['rays']] == [5, 0, 7]
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10), (20, 14), (6, 3), (6, 4)]
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    receipt = combat_receipt(session, identity(command['combat_id'], command['expected_turn_token']))
    assert receipt.actor_character_id == caster.id and receipt.fingerprint == combat_command_fingerprint(command)
    for retry in range(2):
        assert await request(client, f'b199-exact-ai-{retry}', url + '/ai-turn', headers, command) == finished
    assert await saved(db_session, session, combat, caster, observer) == after and planner.await_count == 1
