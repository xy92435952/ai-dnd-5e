"""Two first-square drops still use Thunderwave's saved per-creature push order."""
import json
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
        scene['battlefield']['cells'].append({
            'x': 6, 'y': 4, 'terrain': 'drop', 'label': 'Second twenty-foot ledge',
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


async def ready_cast(client, db, battle, combat_turn_intent):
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
    assert opened['pending_movement'] and opened['movement_used'] == 1
    assert opened['entity_positions'][battle.victim.id] == {'x': 4, 'y': 5, 'z': 20}
    prompt = opened['reaction_prompt']
    assert prompt['trigger'] == 'readied_spell'
    release = {'character_id': battle.hero.id, 'target_id': battle.victim.id,
        'combat_id': battle.combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'ready_spell'}
    first = await command(client, battle, '/reaction', battle.host, release)
    return '/move', move, first, (release, declared, ready)


@pytest.mark.integration
@pytest.mark.parametrize('thunder_ledge', ['feather_fall', 'ready'], indirect=True, ids=['direct', 'ready'])
async def test_thunderwave_two_first_square_falls_resolve_in_initiative_order(
        client, db_session, thunder_ledge, combat_turn_intent):
    battle = thunder_ledge
    later = battle.enemies['later-guard']
    expected_initiative = [row['character_id'] for row in battle.combat.turn_order]
    assert expected_initiative.index(battle.victim.id) < expected_initiative.index(later)
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    initial_rolls = list(battle.rolls)
    battle.queues[6].extend(value for _, value in FALL_DICE)
    ready_records = None
    if battle.mode == 'ready':
        path, parent_request, first, ready_records = await ready_cast(
            client, db_session, battle, combat_turn_intent)
    else:
        path, parent_request, first = await ledger.cast(client, battle)

    await ledger.persisted(db_session, battle)
    assert first['pending_movement'] and battle.rolls == initial_rolls + THUNDERWAVE_DICE
    assert battle.combat.entity_positions[battle.victim.id] == FIRST_EDGE
    assert battle.combat.entity_positions[later] == SECOND_ORIGIN
    assert battle.victim.hp_current == 18
    assert next(e['hp_current'] for e in battle.session.game_state['enemies'] if e['id'] == later) == 88
    assert battle.hero.spell_slots == {'1st': 2} and battle.combat.turn_states[battle.hero.id]['action_used']
    before = await ledger.persisted(db_session, battle)
    first_offer = await fall_prompt(client, battle, battle.victim.id)
    wrong = {**fall_choice(battle, first_offer, 'feather_fall'), 'feather_fall_target_ids': [later]}
    rejected = await client.post(battle.url + '/reaction', headers=battle.guest, json=wrong)
    assert rejected.status_code == 409, rejected.text
    waiting = await ledger.replay_exact(client, battle, 'first-fall-waiting', path, battle.host, parent_request)
    assert waiting['pending_movement'] and await ledger.persisted(db_session, battle) == before

    first_decline = fall_choice(battle, first_offer, 'decline')
    during = await command(client, battle, '/reaction', battle.guest, first_decline)
    await ledger.persisted(db_session, battle)
    assert battle.combat.entity_positions[battle.victim.id] == {**FIRST_EDGE, 'z': 0}
    assert battle.victim.hp_current == 11 and 'prone' in battle.victim.conditions
    assert battle.combat.entity_positions[later] == SECOND_EDGE
    assert battle.rescuer.spell_slots == {'1st': 2}
    assert battle.rolls == initial_rolls + THUNDERWAVE_DICE + FALL_DICE
    second_offer = await fall_prompt(client, battle, later)
    assert second_offer['pending_reaction_id'] != first_offer['pending_reaction_id']
    second_waiting = await ledger.replay_exact(client, battle, 'second-fall-waiting', path, battle.host, parent_request)
    replay_decline = await ledger.replay_exact(client, battle, 'first-decline-waiting', '/reaction', battle.guest, first_decline)
    assert during['pending_movement'] and second_waiting['pending_movement']
    assert during['reaction_prompt']['pending_reaction_id'] == second_offer['pending_reaction_id']
    assert replay_decline == during
    if ready_records:
        assert second_waiting['entity_positions'][battle.victim.id] == {**FIRST_EDGE, 'z': 0}
        assert second_waiting['entity_positions'][later] == SECOND_EDGE
        ready_waiting = await ledger.replay_exact(client, battle, 'ready-release-waiting', '/reaction',
            battle.host, ready_records[0])
        assert ready_waiting['pending_movement']
    second_cast = {**fall_choice(battle, second_offer, 'feather_fall'), 'feather_fall_target_ids': [later]}
    final_reaction = await command(client, battle, '/reaction', battle.guest, second_cast)
    assert not final_reaction['pending_movement']
    saved = await ledger.persisted(db_session, battle)
    assert battle.rescuer.spell_slots == {'1st': 1} and battle.combat.turn_states[battle.rescuer.id]['reaction_used']
    assert battle.hero.spell_slots == {'1st': 2}
    assert battle.combat.entity_positions[later] == SECOND_EDGE
    assert next(e['hp_current'] for e in battle.session.game_state['enemies'] if e['id'] == later) == 88
    assert battle.rolls == initial_rolls + THUNDERWAVE_DICE + FALL_DICE and not any(battle.queues.values())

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
    assert first_movement['path'] == [FIRST_EDGE] and second_movement['path'] == [SECOND_EDGE]
    first_hazard, = first_movement['hazards']
    assert first_hazard['trigger'] == 'fall_damage' and first_hazard['rolled_damage'] == 7
    assert all(hazard.get('rolled_damage') is None for hazard in second_movement['hazards'])
    for body in [first_decline, second_cast]:
        result = await ledger.replay_exact(client, battle, body['reaction_type'], '/reaction', battle.guest, body)
        assert not any(result.get(flag) for flag in ('pending_movement', 'pending_damage', 'pending_defense', 'pending_save'))
    assert await ledger.persisted(db_session, battle) == saved
