"""A presence write must not restore a pre-action copy of the command ledger."""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from models import Session, SessionMember
from services.combat_command_service import remember_combat_response, combat_receipt
from services.gameplay_lock import gameplay_session_lock
from services import room_service
from services.ws_cleanup_service import cleanup_stale_ws_connections

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('operation', ['disconnect', 'stale_cleanup'])
async def test_presence_waits_for_action_and_refreshes_stale_session(engine, db_session,
        sample_module, sample_user, operation):
    room = await room_service.create_room(db_session, user_id=sample_user.id,
        module_id=sample_module.id, save_name='Presence receipt race', max_players=4)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as presence_db:
        stale = await presence_db.get(Session, room.id)
        assert combat_receipt(stale, 'reaction:paid-ready') is None
        if operation == 'stale_cleanup':
            from sqlalchemy import select
            member = await db_session.scalar(select(SessionMember).where(SessionMember.session_id == room.id))
            member.last_seen_at = datetime.utcnow() - timedelta(seconds=90)
            await db_session.commit()
        async def presence():
            if operation == 'disconnect':
                return await room_service.mark_offline(presence_db, room.id, sample_user.id)
            return await cleanup_stale_ws_connections(presence_db)
        task = None
        try:
            async with gameplay_session_lock(room.id):
                task = asyncio.create_task(presence())
                # A real concurrent DB session may finish immediately without the
                # mutation lock. Bound the check and always release the task.
                done, _ = await asyncio.wait({task}, timeout=.1)
                assert not done, 'presence committed while the action owned the session lock'
                async with factory() as action_db:
                    latest = await action_db.get(Session, room.id)
                    remember_combat_response(latest, key='reaction:paid-ready', combat_id='combat',
                        actor_id='caster', payload={'choice': 'ready_spell'}, response={'paid': True})
                    latest.game_state = {**latest.game_state, 'enemies': [{'id':'target', 'hp_current':88}]}
                    await action_db.commit()
            await asyncio.wait_for(task, timeout=2)
        finally:
            if task and not task.done():
                task.cancel()
            if task:
                await asyncio.gather(task, return_exceptions=True)
    async with factory() as verify:
        saved = await verify.get(Session, room.id)
        assert combat_receipt(saved, 'reaction:paid-ready').response == {'paid': True}
        assert saved.game_state['enemies'] == [{'id':'target', 'hp_current':88}]
        assert sample_user.id in saved.game_state['multiplayer']['last_offline_at_by_user_id']


async def test_disconnection_uses_latest_json_even_with_preloaded_orm(engine, db_session,
        sample_module, sample_user):
    room = await room_service.create_room(db_session, user_id=sample_user.id,
        module_id=sample_module.id, save_name='Stale disconnect snapshot', max_players=4)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as presence_db:
        stale = await presence_db.get(Session, room.id)
        async with factory() as action_db:
            latest = await action_db.get(Session, room.id)
            remember_combat_response(latest, key='reaction:paid', combat_id='combat', actor_id='caster',
                payload={'choice':'ready_spell'}, response={'paid':True})
            await action_db.commit()
        assert combat_receipt(stale, 'reaction:paid') is None
        await room_service.mark_offline(presence_db, room.id, sample_user.id)
    async with factory() as verify:
        saved = await verify.get(Session, room.id)
        assert combat_receipt(saved, 'reaction:paid') is not None
