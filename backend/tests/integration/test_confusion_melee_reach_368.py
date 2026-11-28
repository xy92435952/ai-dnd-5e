"""Native Confusion turn commands use actual melee reach and legal targets."""
from unittest.mock import AsyncMock

import pytest

from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_return_order import confusion, logs
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', [
    'reach', 'prone-at-reach', 'vertical-reach', 'above-reach', 'short-weapon',
    'wall', 'half-cover', 'departed', 'charmer', 'new-wall', 'legacy-player-link',
])
async def test_forced_npc_melee_checks_real_target_geometry(
        client, db_session, fighter_battle, combat_turn_intent, recorded_dice, mode):
    session, ward, combat, headers = fighter_battle
    ward.derived = {**ward.derived, 'ac': 15, 'hp_max': 50}
    ward.hp_current = 50
    ward.conditions = ['prone'] if mode == 'prone-at-reach' else []
    ward.known_spells = ward.prepared_spells = ['Shield'] if mode == 'new-wall' else []
    ward.char_class, ward.spell_slots = 'Wizard', {'1st': int(mode == 'new-wall')}
    metadata = confusion(8, target_id='away' if mode == 'departed' else ward.id)
    actor = {**session.game_state['enemies'][0], 'conditions': ['confused'], 'actions': [
        {'name': 'Tentacle', 'type': 'melee', 'reach': 5 if mode == 'short-weapon' else 10,
         'attack_bonus': 5, 'damage': '1d6', 'damage_type': 'slashing'},
        {'name': 'Bite', 'type': 'melee', 'reach': 5, 'attack_bonus': 8, 'damage': '1d10',
         'damage_type': 'piercing'}], 'condition_durations': metadata}
    actors = [actor]
    position = {'x': 7, 'y': 5}
    if mode in {'vertical-reach', 'above-reach'}:
        position = {'x': 6, 'y': 5, 'z': 10 if mode == 'vertical-reach' else 15}
    positions = {ward.id: {'x': 5, 'y': 5}, actor['id']: position}
    if mode == 'departed':
        actors.append({'id': 'away', 'name': 'Away', 'hp_current': 30, 'conditions': [],
            'derived': {'ac': 12}, 'class_resources': {'world_presence': {'status': 'departed'}}})
        positions.update({ward.id: {'x': 2, 'y': 5}, 'away': {'x': 8, 'y': 5}})
    if mode == 'charmer':
        positions[actor['id']] = {'x': 6, 'y': 5}
        actor['conditions'].append('charmed')
        metadata['charmed'] = {'source_id': ward.id}
    if mode == 'legacy-player-link':
        ward.session_id = None
    combat.entity_positions = positions
    combat.grid_data = {'6_5': 'wall'} if mode == 'wall' else {'6_5': 'half_cover'} if mode == 'half-cover' else {}
    session.game_state = {**session.game_state, 'enemies': actors}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 13], damage=[4])
    url = f'/game/combat/{session.id}'

    async def post(suffix, body, status=200):
        reply = await client.post(url + suffix, headers=headers, json=body)
        assert reply.status_code == status, reply.text
        return reply.json()

    command = await combat_turn_intent(session.id)
    start = await post('/end-turn', command)
    legal = mode in {'reach', 'prone-at-reach', 'vertical-reach', 'half-cover', 'new-wall', 'legacy-player-link'}
    if mode == 'new-wall':
        wait = start.get('reaction_prompt')
        assert wait and rolls == [(20, 12)]
        assert await post('/end-turn', command) == start
        await db_session.refresh(combat)
        combat.grid_data = {**combat.grid_data, '6_5': 'wall'}
        await db_session.commit()
        selection = {'character_id': ward.id, 'combat_id': combat.id,
            'pending_reaction_id': wait['pending_reaction_id'], 'target_id': actor['id'],
            'reaction_type': 'shield', 'spell_slot_level': 1}
        await post('/reaction', selection, status=409)
        selection['reaction_type'] = 'decline'
        selection.pop('spell_slot_level')
        settled = await post('/reaction', selection)
        assert settled['reaction_effect']['cancelled'] and await post('/reaction', selection) == settled
    terminal = await post('/end-turn', command)
    assert await post('/end-turn', command) == terminal
    await db_session.refresh(ward)
    attack = terminal['confusion_turn']['attack']
    assert terminal['confusion_turn']['adjacent_target_ids'] == ([ward.id] if legal else [])
    if not legal:
        assert not attack['applied'] and not rolls and ward.hp_current == 50
        return
    if mode == 'new-wall':
        assert not attack['hit'] and rolls == [(20, 12)]
        assert ward.hp_current == 50 and ward.spell_slots == {'1st': 1}
        return
    assert (attack['target_id'], attack['damage'], ward.hp_current) == (ward.id, 4, 46)
    assert attack['attack']['enemy_action']['name'] == 'Tentacle'
    assert attack['attack']['target_ac'] == (17 if mode == 'half-cover' else 15)
    assert attack['attack']['disadvantage'] is (mode == 'prone-at-reach')
    assert rolls == ([(20, 12), (20, 13), (6, 4)] if mode == 'prone-at-reach' else [(20, 12), (6, 4)])


async def test_forced_character_melee_uses_held_reach_after_ai_turn(client, db_session, fighter_battle,
        recorded_dice, monkeypatch):
    session, actor, combat, headers = fighter_battle
    actor.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}]}
    actor.conditions, actor.condition_durations = ['confused'], confusion(8, target_id='target')
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    combat.entity_positions = {actor.id: {'x': 5, 'y': 5}, 'target': {'x': 7, 'y': 5}}
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision',
        AsyncMock(return_value={'action_type': 'end_turn', '_planned': True}))
    queue, rolls = recorded_dice
    queue(d20=[12], damage=[4])
    url = f'/game/combat/{session.id}/ai-turn'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    result = await client.post(url, headers=headers, json=command)
    assert result.status_code == 200, result.text
    attacks = [log.dice_result['confusion_attack'] for log in await logs(db_session, session)
        if (log.dice_result or {}).get('confusion_attack')]
    assert len(attacks) == 1 and attacks[0]['hit'] and attacks[0]['target_id'] == 'target'
    assert attacks[0]['damage_roll']['rolls'] == [4] and rolls == [(20, 12), (10, 4)]
    assert (await client.post(url, headers=headers, json=command)).status_code == 409
    assert rolls == [(20, 12), (10, 4)]


@pytest.mark.parametrize('dead', [False, True])
async def test_forced_melee_distinguishes_downed_from_dead_character(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, dead):
    session, actor, combat, headers, _, ward = shield_battle
    ward.hp_current, ward.conditions = 0, ['unconscious']
    ward.death_saves = {'successes': 0, 'failures': 3 if dead else 0, 'stable': False}
    enemy = {**session.game_state['enemies'][0], 'conditions': ['confused'],
        'actions': [{'name': 'Claw', 'type': 'melee', 'reach': 5, 'attack_bonus': 5,
            'damage': '1d6', 'damage_type': 'slashing'}],
        'condition_durations': confusion(8, target_id=ward.id)}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
    combat.entity_positions = {actor.id: {'x': 1, 'y': 1}, enemy['id']: {'x': 6, 'y': 5},
        ward.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 13], damage=[4, 3])
    result = await client.post(f'/game/combat/{session.id}/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert result.status_code == 200, result.text
    attack = result.json()['confusion_turn']['attack']
    await db_session.refresh(ward)
    if dead:
        assert not attack['applied'] and not rolls and ward.death_saves['failures'] == 3
    else:
        assert attack['hit'] and attack['attack']['is_crit'] and attack['target_id'] == ward.id
        assert ward.death_saves['failures'] == 2 and rolls == [(20, 12), (20, 13), (6, 4), (6, 3)]
