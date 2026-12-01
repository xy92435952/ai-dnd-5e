"""Observe the selected volume through player and NPC senses."""
from unittest.mock import AsyncMock

import pytest

from schemas.physical_damage import TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_exploration_illusion_interaction import interact, observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import add_observer, cantrip_scene, endpoint, make_request  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('volume, visitor_x, heard, far_npc', [
    ('whisper', 4, True, False), ('whisper', 3, False, False),
    ('normal', 1, True, False), ('normal', 0, False, False), ('scream', 0, True, True),
])
async def test_continuous_sound_volume_changes_actor_and_authored_npc_hearing(
        client, db_session, two_observers, monkeypatch, volume, visitor_x, heard, far_npc):
    session, caster, visitor, owner, guest = two_observers
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[visitor.id] = TouchPosition(x=visitor_x, y=5)
    add_observer(state, 'near', {'x': 8, 'y': 5}, hearing=20)
    add_observer(state, 'far', {'x': 13, 'y': 5}, hearing=20)
    add_observer(state, 'behind-wall', {'x':8, 'y':7}, hearing=20)
    add_observer(state, 'deaf', {'x':9, 'y':5}, hearing=20, deafened=True)
    add_observer(state, 'sight-only', {'x':10, 'y':5}, hearing=None, sight=30)
    write_gameplay_state(session, state)
    await db_session.commit()
    choose = AsyncMock(return_value='{"choices":{"1":"listen","2":"listen"}}')
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', choose)
    command = {**make_request(session, caster, 'minor-illusion', ''),
        'illusion_description': '廊下轻轻的脚步声', 'sound_volume': volume}
    url = endpoint(session)
    first = await client.post(url, headers=owner, json=command)
    assert first.status_code == 200, first.text
    assert first.json()['world_tick'] == 1
    assert (await client.post(url, headers=owner, json=command)).content == first.content
    assert choose.await_count == 1
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert effect.sound_volume == volume
    assert set(effect.observer_rulings) == ({'near', 'far'} if far_npc else {'near'})
    own, = (await observe(client, session, caster, owner))['observed_sounds']
    assert own['sound_volume'] == volume
    other = await observe(client, session, visitor, guest)
    if heard:
        assert other['observed_sounds'][0] == own
    else:
        assert 'observed_sounds' not in other
        forged = interact(session, visitor, own['id'], 'examine')
        assert (await client.post(url, headers=guest, json=forged)).status_code == 409
    public = await client.get(f'/game/sessions/{session.id}', headers=guest)
    assert '廊下轻轻的脚步声' not in public.text and 'sound_volume' not in public.text


async def test_each_scheduled_cue_uses_its_own_volume(client, db_session, two_observers, monkeypatch):
    session, caster, visitor, owner, guest = two_observers
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[visitor.id] = TouchPosition(x=2, y=5)
    add_observer(state, 'far', {'x': 12, 'y': 5}, hearing=20)
    write_gameplay_state(session, state)
    await db_session.commit()
    choose = AsyncMock(return_value='{"choices":{"1":"listen"}}')
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', choose)
    command = {**make_request(session, caster, 'minor-illusion', ''), 'sound_schedule': [
        {'offset_rounds':0, 'description':'第一声', 'sound_volume':'whisper'},
        {'offset_rounds':1, 'description':'第二声', 'sound_volume':'scream'},
    ]}
    url = endpoint(session)
    original = await client.post(url, headers=owner, json=command)
    assert original.status_code == 200, original.text
    first, = (await observe(client, session, caster, owner))['observed_sounds']
    assert first['description'] == '第一声' and first['sound_volume'] == 'whisper'
    assert 'observed_sounds' not in await observe(client, session, visitor, guest)
    assert not choose.called
    await db_session.refresh(session)
    step = await client.post(url, headers=owner, json=make_request(session, caster, 'mage-hand', ''))
    assert step.status_code == 200, step.text
    second, = (await observe(client, session, visitor, guest))['observed_sounds']
    assert second['id'] == first['id'] and second['description'] == '第二声' and second['sound_volume'] == 'scream'
    assert choose.await_args.args[0] == '第二声（尖叫）' and choose.await_count == 1
    assert (await client.post(url, headers=owner, json=command)).content == original.content
    assert choose.await_count == 1
