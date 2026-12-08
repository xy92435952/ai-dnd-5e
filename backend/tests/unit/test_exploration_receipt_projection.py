from copy import deepcopy

import pytest

from models import Session
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.exploration_reaction_service import project_saved_exploration_response
from services.game_action_idempotency_service import get_cached_action_response


def setup_chain(*, chain, live, viewer='host'):
    session = Session(id='receipt-session', user_id='host', module_id='module', game_state={})
    state = read_gameplay_state(session)
    for parent, child in chain.items():
        state.adjudication.reactions[parent] = {'character_id': 'actor', 'response': {
            'exploration_reaction_prompt': {'id': child} if child else None}}
    write_gameplay_state(session, state)
    if live:
        session.game_state = {**session.game_state, 'pending_exploration_reaction': {
            'id': live, 'type': 'indomitable', 'reactor_user_id': viewer,
            'reactor_character_id': 'actor', 'save_result': {'d20': 1}, 'context': 'current context'}}
    return session


@pytest.mark.parametrize('chain,live,expected', [
    ({}, 'a', 'a'), ({'a': 'b'}, 'b', 'b'), ({'a': 'b', 'b': 'c'}, 'c', 'c'),
    ({'a': None}, None, None), ({'a': None}, 'later', None),
    ({}, 'later', None), ({'a': 'evicted'}, 'later', None),
    ({'a': 'b', 'b': 'a'}, 'b', None),
])
def test_pure_projection_does_not_mutate_receipt_or_session(chain, live, expected):
    session = setup_chain(chain=chain, live=live)
    original = {'type': 'exploration', 'narrative': 'old narrative',
                'exploration_reaction_prompt': {'id': 'a', 'context': 'old context'}}
    before = deepcopy(session.game_state)
    result = project_saved_exploration_response(session, original, viewer_user_id='host')
    assert (result['exploration_reaction_prompt'] or {}).get('id') == expected
    assert result['narrative'] == 'old narrative' and original['exploration_reaction_prompt']['context'] == 'old context'
    if expected: result['exploration_reaction_prompt']['save_result']['d20'] = 20
    assert session.game_state == before


def test_live_prompt_uses_current_viewer_and_does_not_expose_another_players_choice():
    session = setup_chain(chain={'a': 'b'}, live='b', viewer='guest')
    response = {'exploration_reaction_prompt': {'id': 'a', 'reactor_user_id': 'host'}}
    assert project_saved_exploration_response(session, response, viewer_user_id='host')['exploration_reaction_prompt'] is None
    assert project_saved_exploration_response(session, response, viewer_user_id='guest')['exploration_reaction_prompt']['id'] == 'b'


def test_action_record_uses_current_viewer_and_returns_detached_data():
    session = setup_chain(chain={}, live='a', viewer='guest')
    session.game_state = {**session.game_state, 'action_idempotency': {'root': {
        'status': 'completed', 'fingerprint': 'same', 'user_id': 'host',
        'response': {'narrative': 'original', 'exploration_reaction_prompt': {'id': 'a'}}}}}
    result = get_cached_action_response(session, key='root', fingerprint='same', viewer_user_id='host')
    assert result['exploration_reaction_prompt'] is None
    guest = get_cached_action_response(session, key='root', fingerprint='same', viewer_user_id='guest')
    assert guest['exploration_reaction_prompt']['id'] == 'a'
    result['narrative'] = 'modified'
    assert session.game_state['action_idempotency']['root']['response']['narrative'] == 'original'


def test_no_original_prompt_does_not_adopt_new_live_prompt():
    session = setup_chain(chain={}, live='later')
    for response in ({'narrative': 'original'}, {'narrative': 'original', 'exploration_reaction_prompt': None}):
        assert project_saved_exploration_response(session, response, viewer_user_id='host') == response
