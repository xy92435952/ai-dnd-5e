"""Real Feather Fall slot selection and original reaction receipts."""
import pytest

from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_reaction_move_feather_fall_173 import (
    authored_reaction_drop, start_reaction_move, upload_env,  # noqa: F401
)
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    add_carrier_ledge, fall_choice, grouped_prompt, native,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['explicit', 'legacy', 'slot-spent'])
async def test_single_exploration_feather_slot_choice(client, db_session, falling, mode):
    session, caster, target, headers, url, body = falling
    caster.level = 7
    caster.spell_slots = {'1st': 1, '4th': 1}
    original_hp = target.hp_current
    await db_session.commit()

    response = await client.get(url, headers=headers)
    assert response.status_code == 200
    pending = response.json()['game_state']['pending_exploration_reaction']
    assert pending['id'] == body['prompt_id']
    path = url+'/exploration-reaction'
    chosen = body if mode == 'legacy' else {**body, 'spell_slot_level': 4}
    if mode == 'slot-spent':
        caster.spell_slots = {'1st': 1, '4th': 0}
        await db_session.commit()
        stale = await client.post(path, headers=headers, json=chosen)
        assert stale.status_code == 409, stale.text
        await db_session.refresh(session)
        await db_session.refresh(target)
        assert target.hp_current == original_hp
        assert session.game_state['pending_exploration_reaction']['id'] == body['prompt_id']
        await db_session.refresh(caster)
        assert caster.spell_slots == {'1st': 1, '4th': 0}
        choice = {**body, 'spell_slot_level': 1}
    else:
        choice = chosen
    response = await client.post(path, headers=headers, json=choice)
    assert response.status_code == 200, response.text
    ring = 4 if mode == 'explicit' else 1
    assert response.json()['reaction_effect']['slot_level_number'] == ring
    assert [row.get('spell_slot_level') for row in pending['options']] == [1, 4]
    await db_session.refresh(caster)
    await db_session.refresh(target)
    assert caster.spell_slots == {'1st': int(ring == 4), '4th': 0 if mode == 'slot-spent' else int(ring == 1)}
    assert target.hp_current == original_hp
    assert (await client.post(path, headers=headers, json=choice)).json() == response.json()
    assert (await client.post(path, headers=headers, json={**body, 'spell_slot_level': 2})).status_code == 409


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_grouped_combat_feather_slot_drives_the_counterspell_and_saved_receipts(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    caster.level = 7
    caster.derived = calc_derived('Wizard', 7, caster.ability_scores)
    caster.spell_slots = {'1st': 2, '4th': 1}
    await add_carrier_ledge(db_session, battle)
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    url, _, damage, before_damage, move, _ = await start_reaction_move(client, battle)
    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = {**fall_choice(caster, combat, prompt, [passenger]), 'spell_slot_level': 4}
    await native(client, url, '/reaction', host, {**cast, 'spell_slot_level': 2}, status=409)
    pending = await native(client, url, '/reaction', host, cast)
    assert pending['pending_counterspell'] and pending['pending_movement']
    assert [row.get('spell_slot_level') for row in prompt['options']] == [1, 4]
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2, '4th': 0}
    saved, = windows(session).values()
    assert saved.stack[0].spell_level == 4 and saved.cast_state['payment']['slot_level_number'] == 4
    assert await native(client, url, '/reaction', host, cast) == pending
    await native(client, url, '/reaction', host, {**cast, 'spell_slot_level': 1}, status=409)

    counter = pending['reaction_prompt']
    decline = {'character_id': helper.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': counter['pending_reaction_id'], 'reaction_type': 'decline'}
    before = len(rolls)
    queues[20].append(1)
    queues[6].extend([3, 4])
    checked = await native(client, url, '/reaction', host, decline)
    root = checked['reaction_prompt']
    assert root['caster_id'] == caster.id and root['reactor_character_id'] == helper.id
    assert root['spell_level'] == 4 and checked['pending_counterspell']
    await db_session.refresh(session)
    current, = windows(session).values()
    check, = [item for item in current.events if item['kind'] == 'resolved']
    assert (check['dc'], check['d20'], check['success']) == (14, 1, False)
    finish = {**decline, 'target_id': caster.id, 'pending_reaction_id': root['pending_reaction_id']}
    result = await native(client, url, '/reaction', host, finish)
    assert not result['pending_counterspell'] and not result['pending_movement']
    ended = await native(client, url, '/reaction', host, cast)
    assert ended['reaction_effect']['slot_level_number'] == 4
    assert ended['reaction_effect']['target_ids'] == [passenger.id]
    await db_session.refresh(caster)
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    await db_session.refresh(session)
    assert not windows(session)
    assert caster.spell_slots == {'1st': 2, '4th': 0}
    assert (carrier.hp_current, passenger.hp_current) == (23, 30)
    assert await native(client, url, '/reaction', host, cast) == ended
    assert await native(client, url, '/reaction', host, finish) == result
    assert not (await native(client, url, '/reaction', host, decline))['pending_counterspell']
    assert not (await native(client, url, '/reaction', guest, move))['pending_movement']
    assert (await native(client, url, '/damage-roll', host, damage))['total_damage'] == before_damage['total_damage']
    assert rolls[before:] == [(20, 1), (6, 3), (6, 4)]
