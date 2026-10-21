from copy import deepcopy
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from services.graphs.dm_agent_authority_prompt import narration_focus, DM_AUTHORITY_SECTION
from services.graphs.dm_agent_director import build_turn_brief
from services.graphs.dm_agent_explore_prompt import build_explore_system
from services.graphs.dm_agent_combat_prompt import COMBAT_SYSTEM


def test_authoritative_resolution_wins_over_keywords_and_cannot_mutate_state():
    state = {'player_action': '问问能不能再试一次，然后休息', 'game_state': {
        'resolved_check': {'check_id': 'check', 'result': {'success': False}},
        'current_actor_id': 'hero', 'characters': []}}
    before = deepcopy(state)
    brief = build_turn_brief(state)
    assert narration_focus(state, brief) == 'resolve_check'
    assert '不要要求重掷' in build_explore_system(state)
    assert state == before


def test_old_and_new_encounter_records_both_receive_aftermath_guidance():
    for key in ('previous_encounter', 'last_encounter_result'):
        state = {'player_action': '看看战后现场，先不做什么', 'game_state': {key: {'status': 'ended'}}}
        assert narration_focus(state, build_turn_brief(state)) == 'aftermath'


def test_shared_authority_and_combat_role_do_not_schedule_duplicate_ai_turns():
    from services.graphs.multiplayer_dm_prompts import MULTIPLAYER_TABLE_SYSTEM
    assert DM_AUTHORITY_SECTION in MULTIPLAYER_TABLE_SYSTEM
    assert DM_AUTHORITY_SECTION in COMBAT_SYSTEM
    assert '依次控制所有AI单位' not in COMBAT_SYSTEM
    assert '循环取用' not in COMBAT_SYSTEM
    assert 'ai_turns 必须为 []' in COMBAT_SYSTEM


@pytest.mark.asyncio
async def test_phase_prompt_uses_existing_single_model_call(monkeypatch):
    from services.graphs import dm_agent_nodes
    call = AsyncMock(return_value=SimpleNamespace(content='{}'))
    monkeypatch.setattr(dm_agent_nodes, 'get_llm', lambda **kw: SimpleNamespace(ainvoke=call))
    await dm_agent_nodes.explore_dm({'player_action': '我问队友愿不愿协助', 'game_state': {},
                                  'messages': [], 'module_context': ''})
    assert call.await_count == 1
    messages = call.call_args.args[0]
    assert '先回答对话或协作请求' in messages[0].content
