"""A durable end-save log has one identity across commands, WS and reloads."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from models import GameLog
from tests.integration.test_condition_save_sources import affect,stage,choice
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark=pytest.mark.integration


@pytest.mark.parametrize('condition',['blinded','confused'])
@pytest.mark.parametrize('reroll',[False,True])
async def test_end_save_log_identity_survives_command_and_reaction_replay(client,db_session,
        fighter_battle,combat_server_dice,monkeypatch,condition,reroll):
    session,hero,combat,headers,url,body=await stage(db_session,fighter_battle,condition,1 if reroll else 20)
    sent=AsyncMock()
    monkeypatch.setattr('api.combat._shared._broadcast_combat',sent)
    monkeypatch.setattr('api.combat.turns._broadcast_combat',sent)
    first=await client.post(url+'/end-turn',headers=headers,json=body)
    assert first.status_code==200,first.text
    if reroll:
        assert first.json()['pending_save'] and not first.json().get('end_save_logs')
        request=choice(hero,combat,first.json()['reaction_prompt'])
        combat_server_dice(d20=[20],damage=[1])
        done=await client.post(url+'/reaction',headers=headers,json=request)
    else:done=first
    assert done.status_code==200,done.text
    entries=done.json()['end_save_logs']
    assert len(entries)==1 and entries[0]['role']=='system' and entries[0]['id']
    row=await db_session.get(GameLog,entries[0]['id'])
    assert row and entries[0]['content']==row.content and entries[0]['dice_result']==row.dice_result
    assert '_condition_save_source' not in str(entries) and 'condition_instance_id' not in str(entries)
    assert sent.await_args.args[2].model_dump()['end_save_logs']==entries
    replay=await client.post(url+'/end-turn',headers=headers,json=body)
    assert replay.status_code==200 and replay.json()['end_save_logs']==entries
    if reroll:
        replay=await client.post(url+'/reaction',headers=headers,json=request)
        assert replay.status_code==200 and replay.json()['end_save_logs']==entries
    public=await client.get(f'/game/sessions/{session.id}',headers=headers)
    assert public.status_code==200
    assert [r['id'] for r in public.json()['logs'] if r['id']==row.id]==[row.id]
    persisted=(await db_session.scalars(select(GameLog).where(GameLog.session_id==session.id))).all()
    assert sum(log.content==row.content for log in persisted)==1
    await db_session.refresh(hero)
    assert hero.class_resources['indomitable_remaining']==(1 if reroll else 2)


async def test_multiple_end_saves_keep_separate_durable_log_ids(client,db_session,fighter_battle):
    session,hero,combat,headers,url,body=await stage(db_session,fighter_battle,'blinded',20)
    affect(hero,'confusion-caster','confused',20)
    await db_session.commit()
    done=await client.post(url+'/end-turn',headers=headers,json=body)
    assert done.status_code==200,done.text
    entries=done.json()['end_save_logs']
    assert len(entries)==2 and len({row['id'] for row in entries})==2
    assert {row['dice_result']['type'] for row in entries}=={'condition_end_save','confusion_end_save'}
    replay=await client.post(url+'/end-turn',headers=headers,json=body)
    assert replay.status_code==200 and replay.json()['end_save_logs']==entries
    public=(await client.get(f'/game/sessions/{session.id}',headers=headers)).json()
    for entry in entries:
        assert sum(row['id']==entry['id'] for row in public['logs'])==1
