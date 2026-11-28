"""Native hostile Feather Fall spends the persistent slot of an authored NPC."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, Module
from schemas.gameplay import WorldEntity
from services.combat_ai_move_continuation_service import ai_move_fall_receipt_key
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.graphs.multiplayer_dm_state import MultiplayerDMDecision
from services.langgraph_client import langgraph_client
from tests.integration.test_enemy_move_feather_fall_251 import LEDGE, assert_paid_move, enemy, hostile_ledge
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import native


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


async def test_paid_world_npc_feather_fall_slot_survives_native_reentry(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, hero, _, _, _, host, _, queues, rolls = battle
    url, actor_id, command, plan = await hostile_ledge(db_session, battle, monkeypatch)
    initial = enemy(session, actor_id)
    npc_id = initial['source_monster_id']
    module = await db_session.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    site_id = parsed['scenes'][0]['id']
    monster = next(row for row in parsed['monsters'] if row['id'] == npc_id)
    monster.update({key: initial[key] for key in
        ('char_class', 'level', 'known_spells', 'prepared_spells', 'spell_slots', 'equipment')})
    module.parsed_content = parsed

    state = read_gameplay_state(session)
    state.world.entities[site_id] = WorldEntity(id=site_id, name='C173 Ledge', kind='location')
    state.world.entities[npc_id] = WorldEntity(
        id=npc_id, name=initial['name'], kind='npc', location_id=site_id, state={'hp_current': 100})
    write_gameplay_state(session, state)
    session.game_state = {**session.game_state, 'multiplayer': {
        'game_started': True, 'current_speaker_user_id': session.user_id}}
    await db_session.commit()
    assert initial['spell_slots'] == {'1st': 1, '2nd': 1}
    before = rolls[:]

    result = await native(client, url, '/ai-turn', host, command)
    assert result['entity_positions'][actor_id] == {**LEDGE, 'z': 0}
    assert not result.get('pending_counterspell') and not result.get('pending_movement')
    await assert_paid_move(db_session, combat, actor_id, reaction_used=True, pending=False)
    assert await native(client, url, '/ai-turn', host, command) == result
    plan.assert_awaited_once()
    assert rolls == before
    await db_session.refresh(session)
    paid = enemy(session, actor_id)
    assert paid['spell_slots'] == {'1st': 0, '2nd': 1} and paid['hp_current'] == 100
    combat_id = combat.id
    key = ai_move_fall_receipt_key(combat_id, command['expected_turn_token'])
    original = read_gameplay_state(session).adjudication.combat_commands[key]

    request_id = str(uuid4())
    leave = {'combat_id': combat_id, 'request_id': request_id}
    closed = await native(client, url, '/end', host, leave)
    assert closed['combat_over'] and closed['outcome'] == 'ended'
    assert await native(client, url, '/end', host, leave) == closed
    assert rolls == before

    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'Meet the same ledge guard.',
        'needs_check': {'required': False}, 'player_choices': [],
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': npc_id}],
            'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    monkeypatch.setattr('services.graphs.multiplayer_dm_agent.run_multiplayer_dm_agent',
                        AsyncMock(return_value=MultiplayerDMDecision()))
    queues[20].extend([18, 1, 2, 3, 4])
    reentry = {'session_id': session.id, 'character_id': hero.id, 'action_text': 'Face the ledge guard again.',
        'idempotency_key': str(uuid4())}
    new = await native(client, '/game', '/action', host, reentry)
    assert new['combat_triggered']
    assert await native(client, '/game', '/action', host, reentry) == new
    dm.assert_awaited_once()
    await db_session.refresh(session)
    replacement = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    returning, = session.game_state['enemies']
    assert replacement.id != combat_id and returning['source_monster_id'] == npc_id
    assert rolls == before + [(20, value) for value in (18, 1, 2, 3, 4)]
    assert read_gameplay_state(session).adjudication.combat_commands[key] == original
    assert 'npc_spell_slots' not in repr(await native(client, url, '', host))
    assert returning['spell_slots'] == {'1st': 0, '2nd': 1}, returning['spell_slots']
