import json
import pytest

from services.adjudication_service import check_prompt
from services.campaign_visibility_service import public_game_state
from services.game_exploration_service import execute_exploration_action
from services.gameplay_domain import read_gameplay_state


@pytest.mark.parametrize('from_choice', [False, True])
async def test_internal_table_context_reaches_dm_but_not_saved_check_or_player_snapshot(
    db_session, sample_session, sample_module, sample_character, sample_user, monkeypatch, from_choice,
):
    raw = '我攀上湿滑的高石，尝试举灯。'
    internal = raw + '\n\n【多人分队上下文】\n成员用户：private-member-id'
    if from_choice:
        sample_session.game_state = {**(sample_session.game_state or {}), 'last_turn': {
            'player_choices': [{'text': raw, 'skill_check': True,
                'tags': [{'label': '运动', 'kind': 'check', 'dc': 10}]}]}}
    seen = []
    async def dm(**kwargs):
        seen.append(kwargs['player_action'])
        return {'success':True,'result':json.dumps({'action_type':'skill_check',
            'narrative':'靴子踏上湿滑岩石，等待检定。','needs_check':{
                'required':True,'check_type':'运动','ability':'str','dc':10},
            'state_delta':{},'player_choices':[]})}
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent',dm)
    result = await execute_exploration_action(db=db_session,session=sample_session,module=sample_module,
        characters=[sample_character],actor=sample_character,actor_user_id=sample_user.id,
        action_text=internal,public_action_text=raw,
        action_source='ai_generated_choice' if from_choice else 'human_input')
    assert seen == ([] if from_choice else [internal])
    assert 'private-member-id' not in result['narrative']
    assert result['needs_check']['context'] == raw
    state = read_gameplay_state(sample_session)
    record = state.adjudication.checks[state.adjudication.active_check_id]
    assert record.context == raw
    # An older save can retain its source record while its projections are clean.
    record.context = internal
    assert check_prompt(record)['context'] == raw
    legacy = {'last_turn':{'last_actor_user_id':sample_user.id,'needs_check':{**result['needs_check'],'context':internal}}}
    public = public_game_state(legacy,{},viewer_user_id=sample_user.id,viewer_character_id=sample_character.id)
    assert public['last_turn']['needs_check']['context'] == raw
    assert legacy['last_turn']['needs_check']['context'] == internal
