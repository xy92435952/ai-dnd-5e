import json
import pytest
from services.graphs.companion_dialogue import dialogue_context, validate_dialogue
from services.graphs.dm_agent_nodes import parse_validate


def state(action='我问艾拉有什么建议', **extra):
    return {'player_action': action, 'game_state': json.dumps({'characters': [
        {'id': 'a', 'name': '艾拉', 'is_player': False},
        {'id': 'h', 'name': '真人', 'is_player': False, 'controller': {'kind': 'human'}},
        {'id': 'z', 'name': '昏迷者', 'is_player': False, 'hp_current': 0},
    ], **extra})}


@pytest.mark.parametrize('action', ['我问艾拉有什么建议', '艾拉，你觉得如何？', '向艾拉解释我的计划'])
def test_direct_address_required(action):
    assert dialogue_context(state(action))['addressed'] == ['艾拉']
    assert validate_dialogue({'companion_reactions': ''}, state(action))
    assert not validate_dialogue({'companion_reactions': '[艾拉]: 我建议先观察，但决定在你。'}, state(action))


@pytest.mark.parametrize('line', ['[真人]: 我答应。', '[昏迷者]: 醒来。', '[陌生人]: 知道秘密。', '[艾拉]:', '[艾拉]: 一\n[艾拉]: 二'])
def test_unavailable_or_invalid_speaker_fails(line):
    assert validate_dialogue({'companion_reactions': line}, state())


def test_no_forced_dialogue_for_name_mention_checks_or_unknown_split_membership():
    assert not dialogue_context(state('看看艾拉的装备'))['addressed']
    assert not dialogue_context(state('和艾拉一起走向港口'))['addressed']
    assert not dialogue_context(state(multiplayer_context={'party_groups': [{'id':'a'}, {'id':'b'}]}))['available']
    data = {'companion_reactions':'[艾拉]: 好', 'needs_check': {'required': True}}
    assert not validate_dialogue(data, state())
    assert data['companion_reactions'] == ''


def test_known_name_colon_is_normalized_without_requiring_an_extra_model_call():
    data = {'companion_reactions': '艾拉： 我建议先看公告，由你决定。'}
    assert not validate_dialogue(data, state())
    assert data['companion_reactions'] == '[艾拉]: 我建议先看公告，由你决定。'


def test_player_selected_dialogue_also_requires_answer_but_check_continuation_does_not():
    selected = {**state(), 'action_source':'ai_generated_choice'}
    assert validate_dialogue({'companion_reactions':''}, selected)
    assert not dialogue_context({**selected, 'action_source':'system_action'})['addressed']


def test_third_companion_is_not_lost_to_the_old_optional_speaker_limit():
    current = state('我问第三位同伴有什么建议', characters=[
        {'id': str(index), 'name': name, 'is_player': False}
        for index, name in enumerate(['第一位同伴', '第二位同伴', '第三位同伴'])
    ])
    assert dialogue_context(current)['addressed'] == ['第三位同伴']
    assert not validate_dialogue({'companion_reactions': '[第三位同伴]: 我建议先观察。'}, current)


@pytest.mark.asyncio
async def test_missing_direct_answer_fails_before_checkpoint_and_retry_can_succeed():
    current = state()
    current['llm_output'] = json.dumps({'narrative': '她看向你。', 'companion_reactions': ''})
    failed = await parse_validate(current)
    assert failed['error'] and not failed['messages']
    current['llm_output'] = json.dumps({'narrative': '她看向你。', 'companion_reactions': '[艾拉]: 我还不了解这个地方，先观察吧。'})
    success = await parse_validate(current)
    assert not success['error']
    assert '[艾拉]' in success['messages'][-1].content
