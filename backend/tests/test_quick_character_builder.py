from itertools import product
from typing import get_args
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from api.auth import create_token
from models import Character, SessionMember
from schemas.quick_character import SoulQuizAnswers
from services.dnd_rules import CLASSES
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.spell_source_policy_service import learning_source_error

PATH = '/characters/quick-draft'


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


async def submit(client, headers, body):
    response = await client.post(PATH, headers=headers, json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    req, preview = data['character_request'], data['preview']
    assert sorted(req['ability_scores'].values()) == [8, 10, 12, 13, 14, 15]
    assert len(preview['passive_highlights']) == 3 and req['portrait']['asset_id']
    assert preview['starting_loadout_summary']
    created = await client.post('/characters/create', headers=headers, json=req)
    assert created.status_code == 200, created.text
    actual = created.json()
    assert actual['ability_scores'] == preview['final_scores']
    assert actual['hp_current'] == preview['hp_max']
    assert actual['derived']['ac'] == preview['ac']
    return req


async def test_quiz_matrix(client, sample_module, sample_user):
    choices = {key: get_args(field.annotation) for key, field in SoulQuizAnswers.model_fields.items()}
    assert len(list(product(*choices.values()))) == 64
    for answers in product(*choices.values()):
        await submit(client, auth(sample_user), {
            'module_id': sample_module.id, 'soul_answers': dict(zip(choices, answers)), 'seed': 8})


async def test_every_starting_level_and_class_roundtrips(client, db_session, sample_module, sample_user):
    headers = auth(sample_user)
    assert len(CLASSES) == 13
    for level in range(1, 21):
        sample_module.level_min = level
        await db_session.commit()
        for cls in CLASSES:
            request = await submit(client, headers, {
                'module_id': sample_module.id, 'concept_prompt': f'精灵女{cls}', 'preferred_name': '晨曦',
            })
            assert (request['name'], request['char_class'], request['level']) == ('晨曦', cls, level)
            if level >= 3:
                assert request['subclass']


@pytest.mark.parametrize('level,concept,expected', [
    (1, '满嘴跑火车、怕黑但手极稳的落魄贵族神射手', '游侠'),
    (1, '半精灵女牧师，名叫星露', '牧师'), (1, '龙裔术士', '术士'), (1, '男性邪术师', '邪术师'),
    (3, '矮人战斗大师', '战士'), (3, '精灵幻术法师', '法师'), (3, '游侠双刀', '游侠'),
    (3, '半兽人巨剑圣武士', '圣武士'), (5, '侏儒奇械师', '奇械师'), (5, '游荡者潜行', '游荡者'),
    (5, '暴躁野蛮人', '野蛮人'), (5, '武僧', '武僧'), (5, '半身人德鲁伊', '德鲁伊'),
    (20, '毒舌吟游诗人', '吟游诗人'), (20, 'elf warlock', '邪术师'), (20, '奥法骑士', '战士'),
    (3, 'a dual-wielding fighter named Myra', '战士'), (3, 'myself as a sharpshooter', '游侠'),
    (20, '诡术师', '游荡者'), (20, '精灵女巫师 Wizard', '法师'), (20, '术士', '术士'),
])
async def test_concepts(client, db_session, sample_module, sample_user, level, concept, expected):
    sample_module.level_min = level
    await db_session.commit()
    req = await submit(client, auth(sample_user), {'module_id': sample_module.id, 'concept_prompt': concept})
    assert req['level'] == level and req['char_class'] == expected
    if 'Myra' in concept:
        assert req['name'] == 'Myra' and req['equipment_choice'] == 1
        assert req['fighting_style'] == 'Two-Weapon Fighting'
    if 'myself' in concept:
        assert req['race'] == '人类' and req['fighting_style'] == 'Archery'
    if '星露' in concept:
        assert req['name'] == '星露' and req['race'] == '半精灵' and req['gender'] == 'female'
    if '神射手' in concept:
        assert req['background'] == '贵族' and '怕黑' in req['personality']
    if '双刀' in concept:
        assert req['fighting_style'] == 'Two-Weapon Fighting' and req['equipment_choice'] == 1
    if '奇械师' in concept:
        assert req['subclass'] == 'Battle Smith'
        assert req['artificer_tool'] and req['prepared_spells'] and not req['known_spells']
    if '诗人' in concept:
        assert len(req['magical_secrets']) == 4
    if concept == 'elf warlock':
        assert len(req['tome_cantrips']) == 3 and req['racial_cantrip']
    if concept in ('奥法骑士', '诡术师'):
        assert len(req['unrestricted_spells']) == 4


async def test_authorization_room_policy_and_dry_run(client, db_session, sample_session, sample_module, sample_user):
    session = sample_session
    sample_module.level_min = 20
    sample_module.parsed_content = {'class_restrictions': ['Ranger']}
    sample_module.user_id = str(uuid4())
    session.is_multiplayer = True
    state = read_gameplay_state(session)
    state.rules.spell_sources.allowed_books = ['PHB2014']
    write_gameplay_state(session, state)
    await db_session.commit()
    headers = auth(sample_user)
    payload = {'module_id': sample_module.id, 'concept_prompt': '法师', 'seed': 41}
    assert (await client.post(PATH, json=payload, headers=headers)).status_code == 403
    payload['room_session_id'] = session.id
    assert (await client.post(PATH, json=payload, headers=headers)).status_code == 403
    db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, role='player'))
    await db_session.commit()
    assert (await client.post(PATH, headers=headers, json={**payload, 'inherit_from_character_id': 'other'})).status_code == 403
    assert (await client.post(PATH, headers=headers, json={**payload, 'level': 1})).status_code == 422
    count = await db_session.scalar(select(func.count()).select_from(Character))
    a = await client.post(PATH, headers=headers, json=payload)
    b = await client.post(PATH, headers=headers, json=payload)
    assert a.status_code == 200 and a.json() == b.json()
    assert await db_session.scalar(select(func.count()).select_from(Character)) == count
    req = await submit(client, headers, payload)
    assert req['char_class'] == '游侠' and req['spell_sources']['allowed_books'] == ['PHB2014']
    assert not learning_source_error(req['known_spells'], req['spell_sources'])
