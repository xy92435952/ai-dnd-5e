"""Counterspell reads the same prepared-list authority in combat and exploration."""
from uuid import uuid4

import pytest

from services.character_preparation_service import grant_preparation
from services.combat_turn_state_service import get_turn_state
from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_exploration_counterspell import pair, response_choice  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle, spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_long_casting_player import player_cast, post, start, view  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_subtle_counterspell_287 import actors
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


async def confirm_empty_preparation(client, db, session, actor, headers):
    state = read_gameplay_state(session)
    grant_preparation(state, actor, 'long_rest')
    write_gameplay_state(session, state)
    await db.commit()
    body = {'prepared_spells': [], 'request_id': str(uuid4()),
        'expected_session_revision': session.session_revision}
    result = await client.patch(f'/characters/{actor.id}/prepared-spells', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['prepared_spells'] == [], result.text
    await db.refresh(actor)
    await db.refresh(session)
    assert actor.class_resources['_prepared_spells_confirmed'] is True


@pytest.mark.parametrize('confirmed_empty', [False, True], ids=['legacy-default', 'confirmed-empty'])
async def test_instant_counterspell_preserves_legacy_and_respects_real_preparation(
        client, db_session, counter_battle, recorded_dice, confirmed_empty):
    session, caster, combat, host, _ = counter_battle
    observer, observer_headers, root = await actors(db_session, counter_battle)
    observer.char_class, observer.subclass = 'Wizard', None
    observer.class_resources, observer.known_spells, observer.prepared_spells = {}, ['Counterspell'], []
    observer.spell_slots = {'3rd': 1, '4th': 1}
    # The existing primary enemy counters Magic Missile. Its backup has no slot.
    enemies = session.game_state['enemies']
    session.game_state = {**session.game_state,
        'enemies': [enemies[0], {**enemies[1], 'spell_slots': {}}]}
    if confirmed_empty:
        session.combat_active = False
        await confirm_empty_preparation(client, db_session, session, observer, observer_headers)
        session.combat_active = True
    await db_session.commit()

    roll, rolls = recorded_dice
    roll(d20=[], damage=[] if confirmed_empty else [3])
    url = f'/game/combat/{session.id}'
    first = await request(client, 'original-cast-with-enemy-counter', url + '/spell', host, root)
    before = await request(client, 'current-operator-board', url, observer_headers)
    waiting = before['turn_states'].get(observer.id, {}).get('pending_spell_reaction')
    assert bool(waiting) is not confirmed_empty
    assert bool(first.get('pending_save')) is not confirmed_empty
    if waiting:
        assert waiting['caster_id'] == enemies[0]['id']
        assert [option['spell_slot_level'] for option in waiting['options']] == [3, 4]
        assert waiting['pending_reaction_id'] not in str(first)
        payload = choice(observer, combat, waiting, spell_slot_level=4)
        await request(client, 'other-account-cannot-choose', url + '/reaction', host, payload, status=403)
        effect = await request(client, 'original-countered-with-fourth-ring', url + '/reaction', observer_headers, payload)
        assert await request(client, 'replay-original-counter', url + '/reaction', observer_headers, payload) == effect
    final = await request(client, 'replay-first-spell', url + '/spell', host, root)
    assert final['damage'] == (0 if confirmed_empty else 12)
    assert not final.get('pending_save')
    assert await request(client, 'repeat-first-spell', url + '/spell', host, root) == final
    for row in (session, caster, combat, observer):
        await db_session.refresh(row)
    assert observer.spell_slots == {'3rd': 1, '4th': int(confirmed_empty)}
    assert bool(get_turn_state(combat, observer.id).get('reaction_used')) is not confirmed_empty
    assert caster.spell_slots['1st'] == 2 and rolls == ([] if confirmed_empty else [(4, 3)])


@pytest.mark.parametrize('confirmed_empty', [False, True], ids=['legacy-default', 'confirmed-empty'])
async def test_exploration_counterspell_preserves_legacy_and_respects_real_preparation(
        client, db_session, pair, confirmed_empty):
    session, caster, observer, headers = pair
    observer.prepared_spells = []
    caster.known_spells = caster.prepared_spells = []
    if confirmed_empty:
        await confirm_empty_preparation(client, db_session, session, observer, headers)
    await db_session.commit()

    root, cast = await start(client, session, caster, headers)
    assert cast['awaiting_reaction'] is not confirmed_empty
    projection = await view(client, session, observer, headers)
    assert bool(projection['reaction']) is not confirmed_empty
    if projection['reaction']:
        assert [option['spell_slot_level'] for option in projection['reaction']['options']] == [3, 4]
        payload = await response_choice(client, session, observer, headers, slot=4)
        result = await post(client, session, headers, 'reaction', payload)
        assert result['phase'] == 'interrupted'
        assert await post(client, session, headers, 'reaction', payload) == result
    replay = await post(client, session, headers, 'start', root)
    assert replay['phase'] == ('casting' if confirmed_empty else 'interrupted')
    assert not replay['awaiting_reaction']
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert observer.spell_slots == {'3rd': 2, '4th': int(confirmed_empty)}
    assert (observer.id in budget(session).used) is not confirmed_empty
    assert world_tick(session) == 1
