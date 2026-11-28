"""Native enemy Dash, opportunity fire damage and independent Counterspell ownership."""
from copy import deepcopy
import json

import pytest

from services import instant_counterspell_service
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_opportunity_precision import choice as accept_choice, prepare
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request, saved
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['empty-slot', 'guest-declines', 'guest-counters', 'enemy-counter-counters', 'child-receipt-fault'])
async def test_movement_weapon_absorb_preserves_the_original_dash(client, db_session, shield_battle,
        combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, actor, combat, host, url, original, planner = await prepare(
        client, db_session, shield_battle, combat_turn_intent, monkeypatch, primary=True, level=5)
    ward = shield_battle[-1]
    observer, guest = await add_counter_guest(db_session, session, combat, actor, position=7)
    set_character_control(session, ward, user_id=session.user_id)
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 7, 'y': 8}}
    initiative = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [initiative[key] for key in (actor.id, observer.id, 'target', ward.id)]
    actor.class_resources = {}
    actor.feats = []
    actor.fighting_style = 'Defense'
    actor.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee',
        'equipped': True, 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    enemies = deepcopy(session.game_state['enemies'])
    target = enemies[0]
    eligible = mode != 'empty-slot'
    nested = mode == 'enemy-counter-counters'
    target.update(char_class='Wizard', level=5, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], equipment={}, class_resources={}, conditions=[],
        spell_slots={'1st': int(eligible)})
    target['derived'].update(ac=14, resistances=[], damage_resistances=[])
    if nested:
        backup = enemies[1]
        backup.update(char_class='Wizard', level=5, known_spells=['Counterspell'], prepared_spells=['Counterspell'],
            spell_slots={'3rd': 1}, conditions=[], equipment={}, class_resources={})
        combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 10, 'y': 7}}
        combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': backup['name'], 'is_enemy': True}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()

    dice, rolls = recorded_dice
    dice(d20=[12], damage=[6])
    frozen_rolls = [(20, 12), (8, 6)]
    assert bool(enemy_absorb_payment_choice(session, combat, target,
        [{'damage_type': 'fire', 'damage': 9, 'magical': True}])) is eligible
    original = {**original, 'combat_id': combat.id}
    opening = await request(client, 'elemental-opportunity-original-dash', url + '/ai-turn', host, original)
    first = await saved(db_session, session, combat, actor, observer)
    prompt = opening['reaction_prompt']
    mover = first['turns']['target']
    assert opening['pending_movement'] and prompt['trigger'] == 'opportunity_attack_offer'
    assert first['positions']['target'] == {'x': 7, 'y': 5}
    assert mover['movement_used'] == 1 and mover['action_used'] and mover['movement_max'] == 12
    assert first['enemy']['hp_current'] == 100 and rolls == [] and planner.await_count == 1
    accept = accept_choice(actor, combat, prompt, 'opportunity_attack')
    stage = await request(client, 'elemental-opportunity-pay-attack', url + '/reaction', host, accept)
    paid = await saved(db_session, session, combat, actor, observer)
    raw, mover = paid['enemy'], paid['turns']['target']
    assert paid['turns'][actor.id]['reaction_used'] and rolls == frozen_rolls

    if eligible:
        assert (raw['hp_current'], raw['spell_slots'], bool(mover.get('reaction_used')), paid['positions']['target'],
            mover['movement_used'], bool(stage.get('pending_counterspell'))) == (
                100, {'1st': 0}, True, {'x': 7, 'y': 5}, 1, True
            ), ('Enemy Absorb Elements did not suspend original weapon damage and movement.',
                mode, raw['hp_current'], raw['spell_slots'], paid['positions']['target'], mover['movement_used'])
        assert paid['ally_slots'] == {'3rd': 1} and 'fire_resistance' not in raw['conditions']
        assert stage['pending_movement']
        waiting = await request(client, 'elemental-opportunity-waiting-ai', url + '/ai-turn', host, original)
        assert waiting['pending_movement'] and waiting['pending_counterspell']
        host_board = await request(client, 'elemental-opportunity-host-board', url, host)
        guest_board = await request(client, 'elemental-opportunity-guest-board', url, guest)
        window = guest_board['turn_states'][observer.id]['pending_spell_reaction']
        assert window['caster_id'] == 'target' and window['reactor_character_id'] == observer.id
        assert window['spell_level'] == 1 and window['spell_name'] in {'吸收元素', 'Absorb Elements'}
        assert window['pending_reaction_id'] not in json.dumps([stage, waiting, host_board])
        assert await request(client, 'elemental-opportunity-waiting-replay', url + '/ai-turn', host, original) == waiting
        assert await request(client, 'elemental-opportunity-accept-waiting-replay', url + '/reaction', host, accept) == stage
        decline = mode == 'guest-declines'
        command = counter_choice(observer, combat, window, 'decline' if decline else 'counterspell',
            **({} if decline else {'spell_slot_level': 3}))
        await request(client, 'elemental-opportunity-wrong-controller', url + '/reaction', host, command, status=403)
        await request(client, 'elemental-opportunity-wrong-target', url + '/reaction', guest,
            {**command, 'target_id': actor.id}, status=409)
        assert await saved(db_session, session, combat, actor, observer) == paid and rolls == frozen_rolls
        if mode == 'child-receipt-fault':
            commit_choices = instant_counterspell_service.remember_choices

            async def fail_after_receipt(*args, **kwargs):
                await commit_choices(*args, **kwargs)
                raise RuntimeError('movement weapon child receipt fault')

            with monkeypatch.context() as patch:
                patch.setattr(instant_counterspell_service, 'remember_choices', fail_after_receipt)
                with pytest.raises(RuntimeError, match='movement weapon child receipt fault'):
                    await client.post(url + '/reaction', headers=guest, json=command)
            assert await saved(db_session, session, combat, actor, observer) == paid and rolls == frozen_rolls
            assert await request(client, 'elemental-opportunity-rolled-back-ai', url + '/ai-turn', host, original) == waiting
        answer = await request(client, 'elemental-opportunity-counter-choice', url + '/reaction', guest, command)
        assert not answer.get('pending_counterspell') and not answer.get('pending_movement')
        countered = not (decline or nested)
        assert answer['reaction_effect']['counterspelled'] is countered
        if nested:
            payment, = [event for event in answer['reaction_effect']['counterspell_events']
                        if event['caster_id'] == 'backup' and event['kind'] == 'paid']
            assert payment['slot_level'] == 3 and payment['slot_key'] == '3rd'
    else:
        assert raw['hp_current'] == 91 and raw['spell_slots'] == {'1st': 0}
        assert not mover.get('reaction_used') and not stage.get('pending_counterspell')

    terminal = await request(client, 'elemental-opportunity-terminal-ai', url + '/ai-turn', host, original)
    opportunity, = terminal['opportunity_attacks']
    resisted = mode in {'guest-declines', 'enemy-counter-counters'}
    expected_damage = 4 if resisted else 9
    assert opportunity['damage'] == expected_damage and opportunity['attack_result']['d20'] == 12
    assert opportunity['damage_roll']['rolls'] == [6]
    final = await saved(db_session, session, combat, actor, observer)
    assert final['enemy']['hp_current'] == 100 - expected_damage and final['enemy']['spell_slots'] == {'1st': 0}
    assert ('fire_resistance' in final['enemy']['conditions']) is resisted
    assert final['positions']['target'] == {'x': 6, 'y': 5}
    assert final['turns']['target']['movement_used'] == 2 and final['turns']['target']['action_used']
    assert planner.await_count == 1 and rolls == frozen_rolls
    if eligible:
        assert final['ally_slots'] == {'3rd': int(decline)}
        assert bool(final['turns'].get(observer.id, {}).get('reaction_used')) is not decline
        assert final['turns']['target']['reaction_used'] and final['turns'][actor.id]['reaction_used']
        if nested:
            assert final['game_state']['enemies'][1]['spell_slots'] == {'3rd': 0}
            assert final['turns']['backup']['reaction_used']
        assert not read_gameplay_state(session).adjudication.instant_counter_windows
        assert combat_receipt(session, f"reaction:{accept['pending_reaction_id']}").actor_character_id == actor.id
        assert combat_receipt(session, f"reaction:{command['pending_reaction_id']}").actor_character_id == observer.id
        assert await request(client, 'elemental-opportunity-terminal-ai-replay', url + '/ai-turn', host, original) == terminal
        assert await request(client, 'elemental-opportunity-child-replay', url + '/reaction', guest, command) == answer
        refreshed = await request(client, 'elemental-opportunity-parent-replay', url + '/reaction', host, accept)
        assert not refreshed.get('pending_counterspell') and not refreshed.get('pending_movement')
        assert await request(client, 'elemental-opportunity-parent-repeat', url + '/reaction', host, accept) == refreshed
        assert await saved(db_session, session, combat, actor, observer) == final
        assert rolls == frozen_rolls and planner.await_count == 1
