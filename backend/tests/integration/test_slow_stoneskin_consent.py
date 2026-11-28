"""Live Stoneskin willingness for Slow completion, under the existing internal gate."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn
from tests.integration.test_slow_turn_budget_380 import slowed_fighter  # noqa: F401
from tests.integration.test_stoneskin import consent_to, dust, friend, internal_stoneskin  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', [
    'auto-accepted', 'auto-revoked', 'auto-distant', 'auto-above', 'auto-control-epoch',
    'ai-to-player', 'player-to-ai', 'player-reselect',
])
async def test_slow_stoneskin_rechecks_current_consent_and_touch(
        client, db_session, slowed_fighter, internal_stoneskin, combat_server_dice, monkeypatch, mode):
    session, caster, combat, headers, url, _ = slowed_fighter
    battle = session, caster, combat, headers
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 7
    caster.known_spells = caster.prepared_spells = ['Stoneskin']
    caster.spell_slots = {'4th': 2}
    caster.equipment = {'gear': [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}]}
    caster.derived = calc_derived('Wizard', 7, caster.ability_scores)
    ally = await friend(db_session, battle)
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, ally.id: {'x': 5, 'y': 6},
        'target': {'x': 6, 'y': 5}}
    original_enemy = {**session.game_state['enemies'][0], 'ai_behavior': {'stoneskin_willingness': 'any_caster'}}
    session.game_state = {**session.game_state, 'enemies': [original_enemy]}
    await db_session.commit()
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Stoneskin',
        'spell_level': 4, 'target_id': ally.id, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    control_url = f'/game/sessions/{session.id}/characters/{caster.id}'
    origin_ai = mode.startswith('auto-') or mode == 'ai-to-player'
    if origin_ai:
        await post(client, control_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
    _, grant = await consent_to(client, battle, ally)
    combat_server_dice(d20=[11, 20], damage=[])
    if origin_ai:
        route, declaration = 'ai-turn', turn(combat)
    else:
        proposal = await post(client, url, headers, 'spell-roll', {**turn(combat), 'request_id': str(uuid4()),
            'caster_id': caster.id, 'spell_name': 'Stoneskin', 'spell_level': 4, 'target_id': ally.id})
        route, declaration = 'spell-confirm', {'pending_spell_id': proposal['pending_spell_id']}
    paid = await post(client, url, headers, route, declaration)
    assert (paid.get('dice_detail') or paid['spell_result']['dice'])['slow_spell_delayed']
    await db_session.refresh(caster)
    await db_session.refresh(ally)
    assert caster.spell_slots == {'4th': 1} and dust(caster) == 1
    assert not caster.concentration and 'stoneskin' not in ally.conditions
    await db_session.refresh(combat)
    if not origin_ai:
        await post(client, url, headers, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
    if mode == 'ai-to-player':
        await post(client, control_url, headers, 'controller', {'kind': 'human'})
    elif mode == 'player-to-ai':
        await post(client, control_url, headers, 'controller', {'kind': 'ai', 'policy': 'automatic'})
    if mode in {'auto-revoked', 'player-reselect'}:
        revoked = await post(client, url, headers, 'spell-consent', {'request_id': str(uuid4()), 'combat_id': combat.id,
            'caster_id': caster.id, 'target_id': ally.id, 'action': 'revoke', 'expected_version': grant['version']})
        assert revoked['status'] == 'revoked'
    decide.return_value = {'action_type': 'end_turn', '_planned': True}
    await db_session.refresh(combat)
    await post(client, url, headers, 'ai-turn', turn(combat))
    await db_session.refresh(combat)
    if mode in {'auto-above', 'auto-distant'}:
        combat.entity_positions = {**combat.entity_positions, ally.id: (
            {'x': 5, 'y': 6, 'z': 10} if mode == 'auto-above' else {'x': 5, 'y': 8})}
        await db_session.commit()
    if mode == 'auto-control-epoch':
        from services.character_control_service import set_character_control
        await db_session.refresh(session)
        set_character_control(session, ally, user_id=None, policy='assist')
        set_character_control(session, ally, user_id=ally.user_id)
        await db_session.commit()
    await db_session.refresh(combat)

    if mode in {'ai-to-player', 'player-reselect'}:
        owner = (await client.get(url, headers=headers)).json()
        choice, = owner['turn_states'][caster.id]['slow_spell_completions']
        assert choice['available']
        command = {'pending_spell_id': choice['pending_spell_id']}
        before = deepcopy(combat.turn_states)
        unavailable = await client.post(url+'/spell-confirm', headers=headers, json=command)
        assert unavailable.status_code == 400 and '明确同意' in unavailable.json()['detail']
        selected = {**command, 'completion_target_ids': ['target']}
        unavailable = await client.post(url+'/spell-confirm', headers=headers, json=selected)
        assert unavailable.status_code == 400 and '明确同意' in unavailable.json()['detail']
        await db_session.refresh(combat)
        assert combat.turn_states == before
        npc_grant = await post(client, url, headers, 'spell-consent', {'request_id': str(uuid4()),
            'combat_id': combat.id, 'caster_id': caster.id, 'target_id': 'target',
            'action': 'request', 'expected_version': 0})
        assert npc_grant['status'] == 'accepted'
        done = await post(client, url, headers, 'spell-confirm', selected)
        assert done['target_id'] == 'target'
        assert done['target_state']['condition_durations']['stoneskin']['duration_rounds'] == 600
        assert await post(client, url, headers, 'spell-confirm', selected) == done
    else:
        command = turn(combat)
        done = await post(client, url, headers, 'ai-turn', command)
        if mode == 'auto-accepted':
            assert done['target_id'] == ally.id
            assert await post(client, url, headers, 'ai-turn', command) == done

    await db_session.refresh(caster)
    await db_session.refresh(ally)
    await db_session.refresh(combat)
    assert ('stoneskin' in ally.conditions) is (mode == 'auto-accepted')
    assert bool(caster.concentration) is (mode in {'auto-accepted', 'ai-to-player', 'player-reselect'})
    assert caster.spell_slots == {'4th': 1} and dust(caster) == 1
    assert not get_turn_state(combat, caster.id).get('_slow_delayed_spell')
    assert await post(client, url, headers, route, declaration) == paid
