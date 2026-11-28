"""Enemy Absorb Elements on a player Ready weapon released during an AI Dash."""

from copy import deepcopy

import pytest

from tests.integration.test_ready_enemy_weapon_shield_counters_189 import (  # noqa: F401
    recorded_dice,
    shield_battle,
    spell_battle,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['empty-slot', 'paid-absorb'])
async def test_native_ready_weapon_enemy_absorb(
    client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode
):
    from services.combat_reaction_service import resolve_counterspell_eligibility
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
    from tests.integration import test_ready_enemy_weapon_shield_counters_189 as fixture
    from tests.integration.test_long_casting_counterspell import choice as counter_choice
    from tests.integration.test_ready_trigger_choice import choice as ready_choice

    session, actor, combat, headers, _, observer = shield_battle

    async def post(web_path, payload):
        response = await client.post(web_path, headers=headers, json=payload)
        assert response.status_code == 200, response.text
        return response.json()

    async def fixture_request(_client, _label, web_path, _headers, payload):
        if web_path.endswith('/ready-action'):
            actor.class_resources = {}
            actor.feats = []
            actor.fighting_style = 'Defense'
            actor.equipment = {'weapons': [{'name': 'QA ember blade', 'type': 'melee',
                'equipped': True, 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
            enemies = deepcopy(session.game_state['enemies'])
            target = enemies[0]
            target.update(known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
                spell_slots={'1st': int(mode == 'paid-absorb')}, conditions=[])
            target['derived'].update(ac=14, resistances=[], damage_resistances=[])
            session.game_state = {**session.game_state, 'enemies': enemies}
            await db_session.commit()
        return await post(web_path, payload)

    monkeypatch.setattr(fixture, 'request', fixture_request)
    url, ai, declaration, planner = await fixture.configure_ready(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, mode)
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    roll_dice, rolls = recorded_dice
    roll_dice(d20=[12], damage=[6])
    opening = await post(url + '/ai-turn', ai)
    first = await fixture.saved(db_session, session, combat, actor, observer)
    assert opening['pending_movement'] and opening['reaction_prompt']['trigger'] == 'readied_attack'
    assert first['enemy']['hp_current'] == 100 and planner.await_count == 1 and not rolls
    assert first['turns']['target']['action_used']
    assert first['turns'][actor.id]['ready_action']['action_type'] == declaration['action_type']
    assert not first['turns'][actor.id].get('reaction_used')
    payment = enemy_absorb_payment_choice(
        session, combat, first['enemy'], [{'damage_type': 'fire', 'damage': 9, 'magical': True}])
    assert bool(payment) == (mode == 'paid-absorb')
    assert resolve_counterspell_eligibility(reactor=observer, caster_id='target', combat=combat)['can_counterspell']
    release = ready_choice(actor, combat, opening['reaction_prompt'])
    staged = await post(url + '/reaction', release)
    paid = await fixture.saved(db_session, session, combat, actor, observer)
    original_rolls = [(20, 12), (8, 6)]
    assert rolls == original_rolls
    observed = (paid['enemy']['hp_current'], paid['enemy']['spell_slots'], bool(paid['turns']['target'].get('reaction_used')),
         paid['positions']['target'], paid['turns']['target']['movement_used'], bool(staged.get('pending_counterspell')))
    if payment:
        assert observed == (100, {'1st': 0}, True, first['positions']['target'],
            first['turns']['target']['movement_used'], True), 'Enemy Absorb Elements did not suspend Ready damage and movement.'
        assert staged['pending_movement'] and paid['turns'][actor.id]['reaction_used']
        assert not paid['turns'][actor.id].get('ready_action')
        assert await post(url + '/reaction', release) == staged
        waiting = await post(url + '/ai-turn', ai)
        assert waiting['pending_movement'] and waiting['pending_counterspell']
        assert await post(url + '/ai-turn', ai) == waiting
        board = await client.get(url, headers=headers)
        assert board.status_code == 200
        prompt = board.json()['turn_states'][observer.id]['pending_spell_reaction']
        pending_id = prompt['pending_reaction_id']
        assert staged['reaction_prompt']['pending_reaction_id'] == pending_id
        assert waiting['reaction_prompt']['pending_reaction_id'] == pending_id
        child = counter_choice(observer, combat, prompt, 'decline')
        result = await post(url + '/reaction', child)
        assert not result.get('pending_counterspell') and not result.get('pending_movement')
    else:
        assert observed == (91, {'1st': 0}, False, {'x': 6, 'y': 5}, 2, False)
        assert not staged.get('pending_movement')

    terminal = await post(url + '/ai-turn', ai)
    ready, = terminal['ready_action_results']
    expected_damage = 4 if payment else 9
    assert ready['damage'] == expected_damage and ready['target_id'] == 'target'
    assert ready['attack_result']['d20'] == 12 and ready['damage_roll']['rolls'] == [6]
    assert [(part['damage_type'], part['damage']) for part in ready['damage_components']] == [('fire', 9)]
    final = await fixture.saved(db_session, session, combat, actor, observer)
    assert final['enemy']['hp_current'] == 100 - expected_damage
    assert final['positions']['target'] == {'x': 6, 'y': 5}
    assert final['turns']['target']['movement_used'] == 2
    assert final['turn_index'] == terminal['next_turn_index'] == 0
    if payment:
        assert final['enemy']['spell_slots'] == {'1st': 0}
        assert 'fire_resistance' in final['enemy']['conditions']
        assert final['enemy']['condition_sources']['fire_resistance']
        rider = final['enemy']['class_resources']['absorb_elements']
        assert (rider['damage_type'], rider['damage_dice']) == ('fire', '1d6')
        assert ready['reaction_effect']['type'] == 'absorb_elements'
        (fire,) = ready['damage_resolution_components']
        assert (fire['damage_type'], fire['damage_before_resistance'], fire['damage_after_resistance']) == ('fire', 9, 4)
        assert await post(url + '/ai-turn', ai) == terminal
        assert await post(url + '/reaction', child) == result
        replay = await post(url + '/reaction', release)
        assert not replay.get('pending_counterspell') and not replay.get('pending_movement')
        assert await fixture.saved(db_session, session, combat, actor, observer) == final
    assert rolls == original_rolls and planner.await_count == 1
