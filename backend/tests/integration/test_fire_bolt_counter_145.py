"""Object Fire Bolt resolves its initial counter window before any hit/fire."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle  # noqa: F401
from tests.integration.test_fire_bolt_objects_145 import object_battle, OBJECT
from tests.integration.test_fire_bolt_145 import cast, refresh, spy_dice, assert_public, NAME
from tests.integration.test_long_casting_counterspell import choice, prompt

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('reply', ['decline', 'counterspell'])
async def test_object_counter_cancellation_or_original_paid_continuation(client, db_session,
        counter_battle, combat_server_dice, monkeypatch, reply):
    from services.spell_service import SPELL_REGISTRY
    session, caster, combat, headers, _ = counter_battle
    await object_battle(db_session, counter_battle)
    caster.known_spells = caster.prepared_spells = ['Counterspell']
    caster.spell_slots = {'1st': 3, '3rd': 2}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    url, parent, waiting = await cast(client, counter_battle, target=OBJECT)
    assert waiting.json().get('pending_save'), waiting.text
    assert rolls.call_count == 0
    await refresh(db_session, session, caster, combat)
    profile = read_gameplay_state(session).world.entities[OBJECT].object_combat
    assert profile.hp_current == 30 and not profile.burning
    assert caster.spell_slots == {'1st': 3, '3rd': 2}
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    original_enemies = deepcopy(session.game_state['enemies'])
    saved = await prompt(client, session, caster, headers)
    body = choice(caster, combat, saved, reply, **({'spell_slot_level': 3} if reply == 'counterspell' else {}))
    caster.level = 17
    caster.derived = {**caster.derived, 'spell_attack_bonus': -99, 'spell_save_dc': 99}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, NAME, {**SPELL_REGISTRY[NAME], 'damage_dice': '99d10',
        'cantrip_scale': {'1': '99d10'}})
    done = await client.post(url+'/reaction', headers=headers, json=body)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, session, caster, combat)
    profile = read_gameplay_state(session).world.entities[OBJECT].object_combat
    completed = reply == 'counterspell'
    assert profile.hp_current == (24 if completed else 30) and profile.burning is completed
    assert done.json()['damage'] == (6 if completed else 0), done.text
    assert session.game_state['enemies'] == original_enemies
    assert caster.spell_slots == {'1st': 3, '3rd': 1 if completed else 2}
    assert combat.turn_states[caster.id]['action_used']
    assert bool(combat.turn_states[caster.id].get('reaction_used')) is completed
    assert rolls.call_count == (3 if completed else 0)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    for route, request in (('/reaction', body), ('/spell-confirm', parent)):
        replay = await client.post(url+route, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
        assert replay.json()['damage'] == done.json()['damage']
        assert_public(replay)
        for key in ('fire_bolt_object_plan', 'fire_bolt_object_damage', '_object_bindings'):
            assert key not in replay.text
    assert rolls.call_count == (3 if completed else 0)
