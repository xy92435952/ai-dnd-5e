"""Paid authored exploration falls repeat Laughter saves at the landing boundary."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from services.dnd_character_rules import get_temporary_hp, set_temporary_hp
from services.feather_fall_motion_service import KEY
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import advance_combat_clock, world_tick
from tests.integration import test_combat_feather_fall_expiration_181 as trap
from tests.integration.test_combat_feather_fall_expiration_181 import (  # noqa: F401
    authored_group, carried_fall, falling,
)
from tests.integration.test_feather_fall_group_166 import snapshot
from tests.integration.test_laughter_fall_damage_choices import laughed
from tests.integration.test_long_casting_player import body, post as casting_post, view
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration


async def logs(db, session, kind):
    entries = await db.scalars(select(GameLog).where(GameLog.session_id == session.id))
    return [deepcopy(log.dice_result) for log in entries if (log.dice_result or {}).get('type') == kind]


@pytest.mark.parametrize('carried_fall', ['human-choice'], indirect=True)
@pytest.mark.parametrize(('entry', 'wisdom', 'temp_hp'), [
    pytest.param('exit', (16, 2), 0, id='final-tick-on-exit'),
    pytest.param('world', (16, 2), 10, id='injury-absorbed-by-temp-hp'),
    pytest.param('world', (6, 3), 0, id='failed-laughter-save'),
])
async def test_original_trap_landing_repeats_laughter_once(
        client, db_session, carried_fall, monkeypatch, entry, wisdom, temp_hp):
    b = carried_fall
    b.queues[20].clear()
    for _ in range(9 if entry == 'exit' else 8):
        previous = b.combat.round_number
        b.combat.round_number += 1
        await advance_combat_clock(db_session, b.session, b.combat, previous_round=previous)
    b.combat.current_turn_index = len(b.combat.turn_order) - 1
    await db_session.commit()
    assert b.first.hp_current == b.second.hp_current == 30
    point = b.combat.entity_positions[b.first.id]
    wizard = await laughed(client, db_session, b.session, b.combat, b.caster, b.first, b.host,
        b.queues, monkeypatch, {**point, 'y': point['y'] + 1})
    if temp_hp:
        set_temporary_hp(b.first, temp_hp)
    actor_ids = [*b.actors, wizard]
    await db_session.commit()
    original_spells, original_dice = dict(b.caster.spell_slots), list(b.rolls)
    b.queues[20].extend(wisdom)
    command = {'combat_id': b.combat.id, 'request_id': str(uuid4())}
    exited = await trap.request(client, b, 'handoff-to-exploration', b.url + '/end', b.host, command)
    await snapshot(db_session, b.session, actor_ids)
    assert exited['combat_over'] and not b.session.combat_active

    if entry == 'world':
        assert world_tick(b.session) == 9 and b.first.hp_current == b.second.hp_current == 30
        assert b.first.condition_durations['incapacitated']['save_dc'] == 15
        assert b.rolls == original_dice and not await logs(db_session, b.session, 'feather_fall_expiration')
        assert read_gameplay_state(b.session).world.physical_scene.positions[b.first.id].z == 120
        equip(b.caster)
        b.caster.spell_slots = original_spells
        await db_session.commit()
        current = await view(client, b.session, b.caster, b.host)
        time_request = body(b.caster, current, spell_name='5e_2014:spell:mending',
            target={'item_id': 'key-1', 'break_id': 'split'})
        if temp_hp:
            commit = AsyncSession.commit

            async def drop_reply(db):
                await commit(db)
                raise RuntimeError('landing reply lost after commit')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', drop_reply)
                with pytest.raises(RuntimeError, match='landing reply lost after commit'):
                    await casting_post(client, b.session, b.host, 'start', time_request)
            await db_session.refresh(b.session)
            assert world_tick(b.session) == 10
        advanced = await casting_post(client, b.session, b.host, 'start', time_request)
        assert advanced['credited_rounds'] == 1

    terminal = await snapshot(db_session, b.session, actor_ids)
    assert world_tick(b.session) == 10 and not b.session.combat_active
    assert [b.first.hp_current, b.second.hp_current] == [30 if temp_hp else 24, 22]
    assert get_temporary_hp(b.first) == max(0, temp_hp - 6)
    assert b.caster.spell_slots == original_spells == {'1st': 1}
    assert wizard.spell_slots == {'1st': 0}
    ended = max(wisdom) >= 15
    assert ('incapacitated' in b.first.conditions) is not ended
    assert 'prone' in b.first.conditions and (wizard.concentration is None) is ended
    assert all(read_gameplay_state(b.session).world.physical_scene.positions[actor.id].z == 0 for actor in b.group)

    landings = [row for log in await logs(db_session, b.session, 'feather_fall_expiration')
        for row in log['target_results']]
    by_target = {row['target_id']: row for row in landings}
    assert len(landings) == len(by_target) == 2
    first, second = (by_target[actor.id] for actor in b.group)
    assert first['final_damage'] == 6 and second['final_damage'] == 8
    assert 'condition_damage_save' not in second
    assert first['condition_damage_save']['damage'] == 6 and first['condition_damage_save']['ended'] is ended
    check = first['condition_damage_save']['save']
    assert check['ability'] == 'wis' and check['dc'] == 15 and check['advantage']
    assert [check['d20'], check['other_roll']] == sorted(wisdom, reverse=True)
    save, = await logs(db_session, b.session, 'condition_damage_save')
    assert save == first['condition_damage_save']
    original = {row['target_id']: row['original_trap_resolution'] for row in b.original['targets']}
    paid, = b.session.game_state[KEY]['casts'].values()
    for row in paid['targets']:
        landed = by_target[row['target_id']]
        saved = original[row['target_id']]
        assert row['landed'] and not row['protected'] and saved == row['original_trap_resolution']
        assert landed['save'] == saved['save'] and landed['damage_roll'] == saved['damage_roll']

    if entry == 'world':
        assert await casting_post(client, b.session, b.host, 'start', time_request) == advanced
    else:
        assert {row['target_id']: row for row in exited['feather_fall_expiration_results']} == by_target
    assert await trap.request(client, b, 'replay-original-exit', b.url + '/end', b.host, command) == exited
    assert await snapshot(db_session, b.session, actor_ids) == terminal
    assert await logs(db_session, b.session, 'condition_damage_save') == [save]
    assert b.rolls == original_dice + [(20, die) for die in wisdom] and not any(b.queues.values())
