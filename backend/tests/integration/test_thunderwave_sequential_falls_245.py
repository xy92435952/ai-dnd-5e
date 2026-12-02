"""Two first-square drops still use Thunderwave's saved per-creature push order."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from tests.integration import test_thunderwave_feather_fall_174 as ledger
from tests.integration.test_thunderwave_feather_fall_174 import thunder_ledge, upload_env  # noqa: F401


FIRST_EDGE = {'x': 5, 'y': 5, 'z': 20}
SECOND_ORIGIN = {'x': 5, 'y': 4, 'z': 20}
SECOND_EDGE = {'x': 6, 'y': 4, 'z': 20}
THUNDERWAVE_DICE = [(20, 2), (20, 19), (20, 3), (8, 5), (8, 7)]
FALL_DICE = [(6, 3), (6, 4)]


@pytest.fixture(autouse=True)
def second_authored_drop(monkeypatch):
    upload = ledger.upload

    async def upload_two_drops(client, user, raw):
        package = json.loads(raw)
        scene, = package['content']['scenes']
        first = scene['battlefield']['cells'][0]
        scene['battlefield']['cells'].append({
            'x': first['x'] + 1, 'y': 4, 'terrain': 'drop', 'label': 'Second twenty-foot ledge',
            'fall_from_z_ft': 20, 'landing_z_ft': 0,
        })
        return await upload(client, user, json.dumps(package).encode())

    monkeypatch.setattr(ledger, 'upload', upload_two_drops)


async def command(client, battle, path, headers, payload):
    response = await client.post(battle.url + path, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    ledger.assert_public_response(result)
    return result


async def fall_prompt(client, battle, target):
    response = await client.get(battle.url, headers=battle.guest)
    assert response.status_code == 200, response.text
    result = response.json()
    ledger.assert_public_response(result)
    prompt = result['turn_states'][battle.rescuer.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == target
    assert not prompt.get('falling_targets')
    return prompt


def fall_choice(battle, prompt, kind):
    return {'character_id': battle.rescuer.id, 'target_id': prompt['target_id'],
        'combat_id': battle.combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': kind}


async def ready_cast(client, db, battle, combat_turn_intent, *, movement_cost=1):
    declared = {'entity_id': battle.hero.id, 'combat_id': battle.combat.id, 'action_type': 'spell',
        'target_id': battle.victim.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '雷鸣波', 'spell_level': 1, 'aoe_direction': '1_0', 'area_include_origin': False,
        'area_face_offset_ft': 0, 'expected_turn_token': turn_token(battle.combat), 'request_id': str(uuid4())}
    ready = await command(client, battle, '/ready-action', battle.host, declared)
    await command(client, battle, '/end-turn', battle.host, await combat_turn_intent(battle.session.id))
    await db.refresh(battle.combat)
    assert battle.combat.turn_order[battle.combat.current_turn_index]['character_id'] == battle.victim.id
    move = {'entity_id': battle.victim.id, 'combat_id': battle.combat.id, 'to_x': 6, 'to_y': 4,
        'expected_turn_token': turn_token(battle.combat), 'request_id': str(uuid4())}
    opened = await command(client, battle, '/move', battle.host, move)
    assert opened['pending_movement'] and opened['movement_used'] == movement_cost
    assert opened['entity_positions'][battle.victim.id] == {'x': 4, 'y': 5, 'z': 20}
    prompt = opened['reaction_prompt']
    assert prompt['trigger'] == 'readied_spell'
    release = {'character_id': battle.hero.id, 'target_id': battle.victim.id,
        'combat_id': battle.combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'ready_spell'}
    first = await command(client, battle, '/reaction', battle.host, release)
    return '/move', move, first, (release, declared, ready)


async def delegated_cast(client, db, battle, monkeypatch):
    from services import ai_combat_agent

    response = await client.post(f'/game/sessions/{battle.session.id}/characters/{battle.hero.id}/controller',
        headers=battle.host, json={'kind': 'ai', 'policy': 'assist'})
    assert response.status_code == 200, response.text
    await db.refresh(battle.combat)
    origin = battle.combat.entity_positions[battle.hero.id]
    plan = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Thunderwave',
        'target_id': battle.victim.id, 'spell_level': 1, 'aoe_center': f"{origin['x'] + 1}_{origin['y']}",
        'area_include_origin': False, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    body = {'combat_id': battle.combat.id, 'expected_turn_token': turn_token(battle.combat)}
    first = await command(client, battle, '/ai-turn', battle.host, body)
    return '/ai-turn', body, first, plan


@pytest.mark.integration
@pytest.mark.parametrize('source,thunder_ledge', [
    ('direct', 'feather_fall'), ('ready', 'ready'), ('delegated', 'feather_fall'), ('delegated', 'counter_counter'),
    ('delegated', 'concentration'),
], indirect=['thunder_ledge'], ids=['direct', 'ready', 'delegated', 'delegated-counter-counter',
    'delegated-landing-concentration'])
async def test_thunderwave_two_first_square_falls_resolve_in_initiative_order(
        client, db_session, thunder_ledge, combat_turn_intent, monkeypatch, source):
    battle = thunder_ledge
    later = battle.enemies['later-guard']
    offset = battle.combat.entity_positions[battle.hero.id]['x'] - 3
    first_edge = {**FIRST_EDGE, 'x': FIRST_EDGE['x'] + offset}
    second_origin = {**SECOND_ORIGIN, 'x': SECOND_ORIGIN['x'] + offset}
    second_edge = {**SECOND_EDGE, 'x': SECOND_EDGE['x'] + offset}
    expected_initiative = [row['character_id'] for row in battle.combat.turn_order]
    assert expected_initiative.index(battle.victim.id) < expected_initiative.index(later)
    assert battle.combat.grid_data['_authored_fall_cells'][f"{second_edge['x']}_4"]['fall_from_z_ft'] == 20
    initial_rolls = list(battle.rolls)
    if battle.mode != 'concentration':
        battle.queues[6].extend(value for _, value in FALL_DICE)
    ready_records = plan = None
    child_commands = []
    expected_damage_rolls = initial_rolls + THUNDERWAVE_DICE
    expected_fall_rolls = FALL_DICE
    if source == 'ready':
        path, parent_request, first, ready_records = await ready_cast(
            client, db_session, battle, combat_turn_intent)
    elif source == 'delegated':
        path, parent_request, first, plan = await delegated_cast(client, db_session, battle, monkeypatch)
        if battle.mode == 'concentration':
            assert first['pending_save'] and not first.get('pending_movement')
            read = await client.get(battle.url, headers=battle.host)
            assert read.status_code == 200, read.text
            original = read.json()['turn_states'][battle.victim.id]['pending_indomitable']
            keep = {'character_id': battle.victim.id, 'target_id': battle.victim.id,
                'combat_id': battle.combat.id, 'pending_reaction_id': original['pending_reaction_id'],
                'reaction_type': 'decline'}
            if original.get('pending_spell_id'):
                keep['pending_spell_id'] = original['pending_spell_id']
            first = await command(client, battle, '/reaction', battle.host, keep)
            child_commands.append((battle.host, keep))
            expected_damage_rolls = [*expected_damage_rolls, (20, 20)]
            expected_fall_rolls = [*expected_fall_rolls, (20, 1), (20, 20)]
    else:
        path, parent_request, first = await ledger.cast(client, battle)

    await ledger.persisted(db_session, battle)
    assert first['pending_movement'] and battle.rolls == expected_damage_rolls
    assert battle.combat.entity_positions[battle.victim.id] == first_edge
    assert battle.combat.entity_positions[later] == second_origin
    assert battle.victim.hp_current == 18
    assert next(e['hp_current'] for e in battle.session.game_state['enemies'] if e['id'] == later) == 88
    assert battle.hero.spell_slots == {'1st': 2}
    if source != 'delegated':
        assert battle.combat.turn_states[battle.hero.id]['action_used']
    before = await ledger.persisted(db_session, battle)
    first_offer = await fall_prompt(client, battle, battle.victim.id)
    wrong = {**fall_choice(battle, first_offer, 'feather_fall'), 'feather_fall_target_ids': [later]}
    rejected = await client.post(battle.url + '/reaction', headers=battle.guest, json=wrong)
    assert rejected.status_code == 409, rejected.text
    if source == 'delegated':
        unauthorized = await client.post(battle.url + path, headers=battle.guest, json=parent_request)
        assert unauthorized.status_code == 403, unauthorized.text
        changed = await client.post(battle.url + path, headers=battle.host, json={
            **parent_request, 'expected_turn_token': parent_request['expected_turn_token'] + ':invalid',
        })
        assert changed.status_code == 409, changed.text
        host_view = await client.get(battle.url, headers=battle.host)
        assert host_view.status_code == 200, host_view.text
        assert not host_view.json()['turn_states'].get(battle.rescuer.id, {}).get('pending_attack_reaction')
    waiting = await ledger.replay_exact(client, battle, 'first-fall-waiting', path, battle.host, parent_request)
    assert waiting['pending_movement'] and await ledger.persisted(db_session, battle) == before

    first_decline = fall_choice(battle, first_offer, 'decline')
    during = await command(client, battle, '/reaction', battle.guest, first_decline)
    child_commands.append((battle.guest, first_decline))
    await ledger.persisted(db_session, battle)
    assert battle.combat.entity_positions[battle.victim.id] == {**first_edge, 'z': 0}
    assert battle.victim.hp_current == 11 and 'prone' in battle.victim.conditions
    if battle.mode == 'concentration':
        assert during['pending_movement'] and during['pending_save']
        assert battle.combat.entity_positions[later] == second_origin
        before_reroll = await ledger.persisted(db_session, battle)
        read = await client.get(battle.url, headers=battle.host)
        assert read.status_code == 200, read.text
        concentration = read.json()['turn_states'][battle.victim.id]['pending_indomitable']
        assert concentration['save_result']['ability'] == 'con' and concentration['save_result']['dc'] == 10
        in_concentration = await ledger.replay_exact(client, battle, 'ai-parent-landing-concentration', path,
            battle.host, parent_request)
        assert in_concentration['pending_save'] and in_concentration['pending_movement']
        assert in_concentration['reaction_prompt']['pending_reaction_id'] == concentration['pending_reaction_id']
        assert await ledger.persisted(db_session, battle) == before_reroll
        reroll = {'character_id': battle.victim.id, 'target_id': battle.victim.id, 'combat_id': battle.combat.id,
            'pending_reaction_id': concentration['pending_reaction_id'], 'reaction_type': 'indomitable'}
        during = await command(client, battle, '/reaction', battle.host, reroll)
        child_commands.append((battle.host, reroll))
        await ledger.persisted(db_session, battle)
        assert battle.victim.concentration == 'Bless' and battle.victim.class_resources['indomitable_remaining'] == 0
    assert battle.combat.entity_positions[later] == second_edge
    assert battle.rescuer.spell_slots == {'1st': 2}
    assert battle.rolls == expected_damage_rolls + expected_fall_rolls
    second_offer = await fall_prompt(client, battle, later)
    assert second_offer['pending_reaction_id'] != first_offer['pending_reaction_id']
    second_waiting = await ledger.replay_exact(client, battle, 'second-fall-waiting', path, battle.host, parent_request)
    replay_decline = await ledger.replay_exact(client, battle, 'first-decline-waiting', '/reaction', battle.guest, first_decline)
    assert during['pending_movement'] and second_waiting['pending_movement']
    assert replay_decline['reaction_prompt']['pending_reaction_id'] == second_offer['pending_reaction_id']
    if battle.mode != 'concentration':
        assert replay_decline == during
    if ready_records:
        assert second_waiting['entity_positions'][battle.victim.id] == {**first_edge, 'z': 0}
        assert second_waiting['entity_positions'][later] == second_edge
        ready_waiting = await ledger.replay_exact(client, battle, 'ready-release-waiting', '/reaction',
            battle.host, ready_records[0])
        assert ready_waiting['pending_movement']
    second_cast = {**fall_choice(battle, second_offer, 'feather_fall'), 'feather_fall_target_ids': [later]}
    final_reaction = await command(client, battle, '/reaction', battle.guest, second_cast)
    child_commands.append((battle.guest, second_cast))
    if battle.counterwizard:
        assert final_reaction['pending_counterspell'] and final_reaction['pending_movement'], final_reaction
        in_counter = await ledger.persisted(db_session, battle)
        enemy = battle.enemies['counter-mage']
        counter_read = await client.get(battle.url, headers=battle.host)
        assert counter_read.status_code == 200, counter_read.text
        counter_view = counter_read.json()
        ledger.assert_public_response(counter_view)
        counter = counter_view['turn_states'][battle.counterwizard.id]['pending_spell_reaction']
        assert counter['caster_id'] == enemy
        ai_wait = await ledger.replay_exact(client, battle, 'ai-parent-counter-counter-wait', path,
            battle.host, parent_request)
        assert ai_wait['pending_counterspell'] and ai_wait['pending_movement'], ai_wait
        assert ai_wait['reaction_prompt']['instant_spell_id'] == counter['instant_spell_id']
        counter_choice = {'character_id': battle.counterwizard.id, 'target_id': enemy,
            'combat_id': battle.combat.id, 'pending_reaction_id': counter['pending_reaction_id'],
            'reaction_type': 'counterspell', 'spell_slot_level': 3}
        denied = await client.post(battle.url + '/reaction', headers=battle.guest, json=counter_choice)
        assert denied.status_code == 403, denied.text
        assert await ledger.persisted(db_session, battle) == in_counter
        final_reaction = await command(client, battle, '/reaction', battle.host, counter_choice)
        child_commands.append((battle.host, counter_choice))
    assert not final_reaction['pending_movement']
    saved = await ledger.persisted(db_session, battle)
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.combat.turn_states[battle.rescuer.id]['reaction_used']
    assert battle.hero.spell_slots == {'1st': 2}
    assert battle.combat.entity_positions[later] == second_edge
    assert next(e['hp_current'] for e in battle.session.game_state['enemies'] if e['id'] == later) == 88
    assert battle.rolls == expected_damage_rolls + expected_fall_rolls and not any(battle.queues.values())
    if battle.counterwizard:
        enemy = next(e for e in battle.session.game_state['enemies'] if e['id'] == battle.enemies['counter-mage'])
        assert enemy['spell_slots'].get('3rd', 0) == battle.counterwizard.spell_slots.get('3rd', 0) == 0

    final_parent = await ledger.replay_exact(client, battle, 'original-terminal', path, battle.host, parent_request)
    assert not final_parent['pending_movement']
    if ready_records:
        release, declaration, ready = ready_records
        assert final_parent['movement_used'] == 1
        area, = final_parent['ready_action_results']
        released = await ledger.replay_exact(client, battle, 'ready-release-terminal', '/reaction', battle.host, release)
        assert not any(released.get(flag) for flag in ('pending_movement', 'pending_damage', 'pending_defense', 'pending_save')), released
        assert await ledger.replay_exact(client, battle, 'ready-declaration-terminal', '/ready-action',
            battle.host, declaration) == ready
    else:
        area = final_parent
    rows = ledger.assert_area_results(battle, area)
    first_movement = rows[battle.victim.id]['forced_movement']
    second_movement = rows[later]['forced_movement']
    assert first_movement['distance_ft'] == second_movement['distance_ft'] == 5
    assert first_movement['path'] == [first_edge] and second_movement['path'] == [second_edge]
    first_hazard, = first_movement['hazards']
    assert first_hazard['trigger'] == 'fall_damage' and first_hazard['rolled_damage'] == 7
    assert all(hazard.get('rolled_damage') is None for hazard in second_movement['hazards'])
    for headers, body in child_commands:
        result = await ledger.replay_exact(client, battle, body['reaction_type'], '/reaction', headers, body)
        assert not any(result.get(flag) for flag in ('pending_movement', 'pending_damage', 'pending_defense', 'pending_save'))
    assert await ledger.persisted(db_session, battle) == saved
    if plan:
        plan.assert_awaited_once()


@pytest.mark.integration
@pytest.mark.parametrize('thunder_ledge', ['feather_fall'], indirect=True)
@pytest.mark.parametrize('receipt_change', ['remove', 'fingerprint', 'actor', 'legacy'])
async def test_delegated_thunderwave_validates_existing_or_legacy_wait(
        client, db_session, thunder_ledge, monkeypatch, receipt_change):
    from services.ai_counterspell_service import identity
    from services.combat_command_service import combat_receipt
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state

    battle = thunder_ledge
    battle.queues[6].extend(value for _, value in FALL_DICE)
    path, parent_request, first, plan = await delegated_cast(client, db_session, battle, monkeypatch)
    await ledger.persisted(db_session, battle)
    assert first['pending_movement']
    original = await fall_prompt(client, battle, battle.victim.id)
    accept = fall_choice(battle, original, 'feather_fall')
    key = identity(battle.combat.id, parent_request['expected_turn_token'])
    gameplay = read_gameplay_state(battle.session)
    receipts = gameplay.adjudication.combat_commands
    state = get_turn_state(battle.combat, battle.hero.id)
    saved_cast = state['ai_spell_continuation']
    bound = 'area_fall_ai_receipt_bound'
    if receipt_change == 'legacy':
        saved_cast.pop(bound, None)
        save_turn_state(battle.combat, battle.hero.id, state)
    else:
        assert saved_cast.get(bound) and key in receipts
    if receipt_change == 'fingerprint':
        receipts[key].fingerprint = '0' * 64
    elif receipt_change == 'actor':
        receipts[key].actor_character_id = battle.victim.id
    else:
        receipts.pop(key, None)
    write_gameplay_state(battle.session, gameplay)
    await db_session.commit()
    snapshot = await ledger.persisted(db_session, battle)

    blocked_parent = await client.post(battle.url + path, headers=battle.host, json=parent_request)
    assert blocked_parent.status_code == 409, blocked_parent.text
    assert await ledger.persisted(db_session, battle) == snapshot
    if receipt_change != 'legacy':
        blocked_child = await client.post(battle.url + '/reaction', headers=battle.guest, json=accept)
        assert blocked_child.status_code == 409, blocked_child.text
        assert await ledger.persisted(db_session, battle) == snapshot
    else:
        first_decline = fall_choice(battle, original, 'decline')
        after_first = await command(client, battle, '/reaction', battle.guest, first_decline)
        later = battle.enemies['later-guard']
        second_prompt = await fall_prompt(client, battle, later)
        assert after_first['pending_movement']
        current = await ledger.replay_exact(client, battle, 'legacy-rebound-parent', path, battle.host, parent_request)
        assert current['pending_movement']
        await command(client, battle, '/reaction', battle.guest, fall_choice(battle, second_prompt, 'feather_fall'))
        final = await ledger.replay_exact(client, battle, 'legacy-ai-terminal', path, battle.host, parent_request)
        ledger.assert_area_results(battle, final)
        assert not final['pending_movement']
        await ledger.persisted(db_session, battle)
        assert combat_receipt(battle.session, key).response
        assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'1st': 1}
        assert battle.victim.hp_current == 11 and not any(battle.queues.values())
    plan.assert_awaited_once()
