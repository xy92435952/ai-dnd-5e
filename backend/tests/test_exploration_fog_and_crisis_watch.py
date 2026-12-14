from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from services.campaign_visibility_service import public_game_state
from services.gameplay_domain import public_gameplay_state
from services.room_group_service import ensure_multiplayer_state
from tests.integration.test_passive_whispers_api import room  # noqa: F401


def graph():
    return {
        'current_location_id': 'dock',
        'nodes': [
            {'id': 'dock', 'name': '码头', 'encounter_template_ids': ['alarm', 'unseen']},
            {'id': 'bar', 'name': '酒馆', 'visited': True},
            {'id': 'well', 'name': '古井', 'description': '井底的伏兵', 'enemy_names': ['伏兵']},
            {'id': 'vault', 'name': '密库'},
            {'id': 'path', 'name': '岔路', 'public': True, 'description': '暗道详情'},
        ],
        'edges': [
            {'from': 'dock', 'to': 'bar', 'locked': True, 'dc': 12, 'check_type': 'athletics'},
            {'from': 'dock', 'to': 'well', 'label': '井口石阶'},
            {'from': 'bar', 'to': 'vault', 'label': '暗门'},
            {'from': 'bar', 'to': 'path', 'secret': True, 'label': '暗桥'},
            {'from': 'dock', 'to': 'path', 'hidden': True, 'label': '暗渠'},
        ],
        'encounter_templates': [
            {'id': 'alarm', 'name': '鸣钟', 'location_id': 'dock', 'status': 'claimed',
             'enemy_names': ['隐秘敌人'], 'tactics': '秘密战术'},
            {'id': 'unseen', 'location_id': 'dock', 'status': 'available'},
            {'id': 'trap', 'location_id': 'vault', 'status': 'triggered'},
            {'id': 'gone', 'location_id': 'bar', 'status': 'resolved', 'public': True},
            {'id': 'rumor', 'location_id': 'well', 'status': 'available', 'revealed': True},
        ],
        'selected_encounter_template_id': 'trap',
    }


def gameplay(owner):
    mine = {'scope': 'characters', 'character_ids': [owner]}
    entities = [
        {'id': 'dock', 'kind': 'location', 'name': '码头'},
        {'id': 'well', 'kind': 'location', 'name': '古井', 'visibility': mine,
         'state': {'discovered': True, 'trap': '井底的伏兵'}},
        {'id': 'vault', 'kind': 'location', 'name': '密库'},
        {'id': 'sentinel', 'kind': 'npc', 'name': '密库守卫', 'location_id': 'vault'},
        {'id': 'sailor', 'kind': 'npc', 'name': '水手', 'location_id': 'dock'},
        {'id': 'absent', 'kind': 'npc', 'name': '过客', 'location_id': 'dock', 'state': {'present': False}},
        {'id': 'left', 'kind': 'npc', 'name': '旅人', 'location_id': 'dock', 'state': {'departed': True}},
        {'id': 'away', 'kind': 'npc', 'name': '异客', 'location_id': 'dock', 'state': {'banishment_status': 'active'}},
        {'id': 'key', 'kind': 'object', 'name': '铜钥匙', 'location_id': 'dock'},
        {'id': 'dm-only', 'kind': 'object', 'name': '密函', 'location_id': 'dock', 'visibility': {'scope': 'dm'}},
    ]
    events = [
        {'id': 'dm-clock', 'description': '密令倒计时', 'due_minute': 1850, 'visibility': {'scope': 'dm'}},
        {'id': 'mine', 'description': '私约', 'due_minute': 1790, 'visibility': mine},
        {'id': 'late', 'description': '渡船靠岸', 'due_minute': 1861},
        {'id': 'boat', 'description': '渡船启航', 'due_minute': 1860},
        {'id': 'bell', 'description': '钟楼报警', 'due_minute': 1815, 'rest_location_ids': ['密室位置'],
         'effects': {'facts': [{'id': 'after', 'subject_id': 'dock', 'text': '未来后果'}]}},
        {'id': 'ash', 'description': '点火', 'due_minute': 1815},
        {'id': 'done', 'description': '已发生', 'due_minute': 1400, 'fired': True},
        {'id': 'nap', 'description': '守卫入睡', 'due_minute': 1810,
         'npc_long_rest': {'npc_id': 'sailor', 'phase': 'start'}},
    ]
    return {'world': {'clock': {'elapsed_minutes': 1800, 'subminute_rounds': 4},
                      'location_rest_conditions': {'dock': {'can_sleep': False}},
                      'entities': {e['id']: e for e in entities}, 'events': {e['id']: e for e in events}}}


async def test_session_detail_masks_entire_response_per_operator(client, db_session, room):
    session, host, actor, guest, _ = room
    session.game_state = {**session.game_state, 'location_graph': graph(), 'gameplay': {
        **session.game_state['gameplay'], **gameplay(actor.id)}}
    session.campaign_state = {'clues': [
        {'id': 'rope', 'location_id': 'dock', 'title': '绳结', 'text': '绳结是新的'},
        {'id': 'note', 'location': '码头', 'text': '一张便笺'},
        {'id': 'hidden', 'scene_id': 'dock', 'text': '密信', 'visibility': {'scope': 'dm'}},
        {'id': 'personal', 'scene_id': 'dock', 'text': '个人笔记',
         'visibility': {'scope': 'characters', 'character_ids': [actor.id]}},
    ]}
    for field in ('game_state', 'campaign_state'):
        flag_modified(session, field)
    await db_session.commit()
    await ensure_multiplayer_state(db_session, session.id)
    saved = deepcopy(session.game_state)
    for user in (host, guest):
        response = await client.get(f'/game/sessions/{session.id}', headers={
            'Authorization': f'Bearer {create_token(user.id, user.username)}'})
        assert response.status_code == 200, response.text
        payload = response.json()
        text = json.dumps(payload, ensure_ascii=False)
        for secret in ('密库', 'vault', '暗门', '暗桥', '暗渠', '密函', '密信', '暗道详情', '密室位置',
                       '密令倒计时', 'dm-clock', '已发生', '守卫入睡', '未来后果', '井底的伏兵', 'unseen',
                       '隐秘敌人', '秘密战术', '个人笔记'):
            assert secret not in text
        public = payload['game_state']
        assert public['gameplay']['world']['events'] == {}
        nodes = {n['id']: n for n in public['location_graph']['nodes']}
        templates = public['location_graph']['encounter_templates']
        assert [row['id'] for row in templates] == (['alarm', 'rumor'] if user == host else ['alarm'])
        assert nodes['bar']['fog_state'] == 'explored'
        assert nodes['dock']['fog_state'] == 'current'
        assert nodes['path']['fog_state'] == 'frontier'
        assert nodes['dock']['pins'] == {
            'npcs': [{'id': 'sailor', 'name': '水手'}], 'objects': [{'id': 'key', 'name': '铜钥匙'}],
            'clues': [{'id': 'rope', 'title': '绳结'}, {'id': 'note', 'title': '一张便笺'}]}
        watch = public['gameplay']['crisis_watch']
        assert watch['day_number'] == 2 and watch['phase_label'] == '破晓'
        assert watch['elapsed_minutes'] == 1800 and watch['subminute_rounds'] == 4
        assert watch['rest_allowed'] and not watch['can_sleep']
        deadlines = watch['public_deadlines']
        if user == host:
            assert nodes['well']['fog_state'] == 'frontier' and 'description' not in nodes['well']
            assert deadlines[0]['id'] == 'mine' and deadlines[0]['remaining_minutes'] == 0
            deadlines = deadlines[1:]
        else:
            assert all(word not in text for word in ('古井', '井口石阶', '私约'))
        assert [row['id'] for row in deadlines] == ['ash', 'bell', 'boat', 'late']
        assert deadlines[1] == {'id': 'bell', 'description': '钟楼报警', 'due_minute': 1815,
                                'remaining_minutes': 15, 'urgency': 'imminent'}
        assert [d['urgency'] for d in deadlines[2:]] == ['pressing', 'approaching']
    await db_session.refresh(session)
    assert session.game_state == saved


def test_unidentified_map_has_no_fallback_reveal_and_supports_numeric_ids():
    raw = {'location_graph': {'nodes': [{'id': 0, 'name': '灯塔'}, {'id': 1, 'name': '岬角'}]}}
    assert public_game_state(raw, {})['location_graph'] == {}
    raw['location_graph'].update(current_location_id=0, encounter_templates=[
        {'id': 'watch', 'location_id': '0', 'declared': True},
        {'id': 'private', 'location_id': '0', 'visibility': {'scope': 'dm'}, 'selected': True},
    ])
    public = public_game_state(raw, {})['location_graph']
    assert public['current_location_id'] == '0'
    assert [n['name'] for n in public['nodes']] == ['灯塔']
    assert public['encounter_templates'] == [{'id': 'watch', 'location_id': '0', 'public': True}]


def test_generic_projection_filters_templates_and_never_mutates_source():
    raw = {'location_graph': graph(), 'gameplay': gameplay('me')}
    saved = deepcopy(raw)
    public = public_game_state(raw, {}, viewer_character_id={'me'})['location_graph']
    assert [row['id'] for row in public['encounter_templates']] == ['alarm', 'rumor']
    assert public['nodes'][0]['encounter_template_ids'] == ['alarm']
    assert 'selected_encounter_template_id' not in public
    assert len(public['edges']) == 2 and public['edges'][0]['dc'] == 12
    assert 'enemy_names' not in str(public) and 'tactics' not in str(public)
    assert raw == saved


@pytest.mark.parametrize('hour,phase', [(0, 'night'), (5, 'dawn'), (7, 'day'), (17, 'dusk'), (19, 'night')])
def test_clock_phases(hour, phase):
    state = {'gameplay': {'world': {'clock': {'elapsed_minutes': hour * 60}, 'rest_conditions': {'rest_allowed': False}}}}
    watch = public_gameplay_state(SimpleNamespace(game_state=state))['crisis_watch']
    assert watch['phase_key'] == phase and not watch['rest_allowed']
