"""Already learned third-caster spells use the real fall preview and submit routes."""
import json
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import GameLog
from services.langgraph_client import langgraph_client
from tests.integration.test_feather_fall_materials import falling  # noqa: F401

pytestmark = pytest.mark.integration
CASTERS = [('Fighter', 'Eldritch Knight', 'Feather Fall'),
           ('Rogue', 'Arcane Trickster', '跌落之羽')]


async def learned(db, caster, cls, subclass, name):
    caster.char_class, caster.subclass, caster.level = cls, subclass, 3
    caster.known_spells, caster.prepared_spells, caster.spellbook = [name], [], []
    caster.class_resources = {'third_caster_unrestricted_spells': [name]}
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': ['Small Feather']}
    await db.commit()


@pytest.mark.parametrize('cls,subclass,name', CASTERS)
async def test_learned_third_caster_fresh_fall_preview_then_submit(
    client, db_session, falling, monkeypatch, combat_server_dice, cls, subclass, name,
):
    session, caster, target, headers, url, _ = falling
    await learned(db_session, caster, cls, subclass, name)
    session.game_state = {k: v for k, v in session.game_state.items()
                          if k != 'pending_exploration_reaction'}
    await db_session.commit()
    hp = target.hp_current
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': '踏板断裂，角色坠落。',
        'needs_check': {'required': False},
        'state_delta': {'trap_triggers': [{'target_id': target.id, 'trap': {
            'id': str(uuid4()), 'name': 'New falling shaft', 'save_ability': 'dex',
            'save_dc': 30, 'damage_dice': '2d6', 'damage_type': 'fall',
            'fall_distance_ft': 20, 'half_on_save': False}}]},
        'player_choices': [{'text': '查看落点', 'kind': 'explore'}],
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    combat_server_dice(d20=[1], damage=[3])
    root = {'session_id': session.id, 'character_id': target.id,
            'action_text': '检查踏板。', 'idempotency_key': str(uuid4())}
    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    prompt = started.json().get('exploration_reaction_prompt')
    assert prompt and prompt['type'] == 'feather_fall', started.text
    assert prompt['reactor_character_id'] == caster.id
    assert prompt['damage_prevented'] == 6
    await db_session.refresh(target)
    assert target.hp_current == hp
    saved = await client.get(url, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()['game_state']['pending_exploration_reaction']['id'] == prompt['id']
    request = {'character_id': caster.id, 'reaction_type': 'feather_fall', 'prompt_id': prompt['id']}
    done = await client.post(url+'/exploration-reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    for obj in (session, caster, target):
        await db_session.refresh(obj)
    assert target.hp_current == hp and caster.spell_slots == {'1st': 1}
    assert 'pending_exploration_reaction' not in session.game_state
    assert done.json()['reaction_effect']['material_cost']['consumed'] is False
    state = deepcopy(session.game_state)
    async def no_new_ai(*args, **kwargs):
        raise AssertionError('replay must not run AI')
    def no_new_dice(*args, **kwargs):
        raise AssertionError('replay must not roll again')
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', no_new_ai)
    monkeypatch.setattr('services.dnd_dice.random.randint', no_new_dice)
    assert (await client.post(url+'/exploration-reaction', headers=headers, json=request)).json() == done.json()
    repeated = await client.post('/game/action', headers=headers, json=root)
    assert repeated.status_code == 200 and repeated.json().get('exploration_reaction_prompt') is None
    await db_session.refresh(session)
    assert session.game_state == state
    dm.assert_awaited_once()


@pytest.mark.parametrize('cls,subclass,name', CASTERS)
async def test_saved_fall_prompt_uses_learned_access_and_exact_paid_receipt(
    client, db_session, falling, monkeypatch, cls, subclass, name,
):
    session, caster, target, headers, url, request = falling
    await learned(db_session, caster, cls, subclass, name)
    hp = target.hp_current
    def no_new_dice(*args, **kwargs):
        raise AssertionError('saved fall resolution must not reroll')
    monkeypatch.setattr('services.dnd_dice.random.randint', no_new_dice)
    done = await client.post(url+'/exploration-reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    for obj in (session, caster, target):
        await db_session.refresh(obj)
    assert target.hp_current == hp and caster.spell_slots == {'1st': 1}
    assert done.json()['reaction_effect']['reaction_spent'] is True
    assert done.json()['reaction_effect']['damage_prevented'] == 6
    assert done.json()['reaction_effect']['material_cost']['consumed'] is False
    caster.known_spells, caster.equipment = [], {'gear': []}
    await db_session.commit()
    state = deepcopy(session.game_state)
    logs = list((await db_session.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all())
    replay = await client.post(url+'/exploration-reaction', headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == done.json(), replay.text
    for obj in (session, caster, target):
        await db_session.refresh(obj)
    assert caster.spell_slots == {'1st': 1} and target.hp_current == hp
    assert session.game_state == state
    assert list((await db_session.scalars(select(GameLog.id).where(GameLog.session_id == session.id))).all()) == logs
