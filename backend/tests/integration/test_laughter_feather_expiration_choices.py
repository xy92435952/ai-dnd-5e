"""Actual harm after Feather Fall expires retains the original turn receipt."""
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.long_casting_clock_service import advance_combat_clock, world_tick
from tests.integration import test_boss_feather_fall_179 as boss
from tests.integration import test_combat_feather_fall_expiration_181 as trap
from tests.integration import test_combat_mapped_feather_fall_expiration_281 as mapped
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_boss_feather_fall_179 import native_boss  # noqa: F401
from tests.integration.test_combat_feather_fall_expiration_181 import (  # noqa: F401
    authored_group, carried_fall, falling,
)
from tests.integration.test_laughter_fall_damage_choices import BARDIC, INDOMITABLE, inspire, laughed

pytestmark = pytest.mark.integration


async def open_laughter(client, db, b, hero, target, monkeypatch, *, indomitable):
    point = b.combat.entity_positions[target.id]
    last = b.combat.turn_order[b.combat.current_turn_index]
    wizard = await laughed(client, db, b.session, b.combat, hero, target, b.host, b.queues, monkeypatch,
        {**point, 'y': point['y'] + 1})
    inspire(target, wizard)
    if indomitable:
        target.class_resources = {**target.class_resources, 'indomitable_remaining': 1}
    b.queues[20].extend([10, 7, 19] if indomitable else [12, 8])
    b.queues[6].append(1 if indomitable else 4)
    # Keep the original deadline actor last after adding the test spellcaster.
    order = b.combat.turn_order
    b.combat.turn_order = [row for row in order if row['character_id'] != last['character_id']] + [last]
    b.combat.current_turn_index = len(order) - 1
    await db.commit()


async def read_choice(exchange, owner, other, identity, key):
    outsider = await exchange('other-view', other)
    assert not outsider['turn_states'][identity].get(key)
    own = await exchange('save-owner', owner)
    prompt = own['turn_states'][identity][key]
    assert 'continuation' not in prompt
    return prompt


async def resolve_deadline(exchange, persisted, combat, owner, other, victim, other_id, damage, *,
                           twice=False, endpoint='/end-turn'):
    root = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    if endpoint == '/end-turn':
        root['request_id'] = str(uuid4())
    waiting = await exchange('original-expiry', other, endpoint, root)
    assert waiting.get('pending_after_damage') and waiting.get('pending_save'), (
        waiting.get('turn_start_hazard'), combat.current_turn_index, combat.round_number)
    assert not waiting.get('pending_concentration') and not waiting['pending_damage']
    assert not waiting['reaction_prompt']
    assert waiting['turn_start_hazard']['pending_after_damage']
    partial, = trap.public_expiry_rows(waiting)
    assert partial['target_id'] == victim.id and partial['final_damage'] == damage
    pending = await read_choice(exchange, owner, other, victim.id, BARDIC)
    assert pending['applied_damage'] == damage
    req = {'combat_id': combat.id, 'character_id': victim.id, 'target_id': victim.id,
        'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'bardic_spell_save'}
    paused = await persisted()
    await exchange('forbidden-choice', other, '/reaction', req, status=403)
    await exchange('wrong-target', owner, '/reaction', {**req, 'target_id': other_id}, status=409)
    assert await exchange('same-waiting-turn', other, endpoint, root) == waiting
    assert await persisted() == paused

    finished = await exchange('use-inspiration', owner, '/reaction', req)
    if twice:
        assert finished['pending_after_damage'] and finished['pending_save']
        replacement = await read_choice(exchange, owner, other, victim.id, INDOMITABLE)
        assert replacement['save_result']['ability'] == 'wis'
        assert replacement['pending_reaction_id'] != pending['pending_reaction_id']
        intermediate = await exchange('same-turn-during-indomitable', other, endpoint, root)
        assert intermediate['pending_after_damage'] and intermediate['pending_save']
        assert not intermediate.get('reaction_prompt')
        assert not intermediate['turn_start_hazard'].get('pending_reaction_id')
        req = {**req, 'pending_reaction_id': replacement['pending_reaction_id'], 'reaction_type': 'indomitable'}
        finished = await exchange('use-indomitable', owner, '/reaction', req)
        assert finished['dice_roll']['label'] == '不屈：受伤豁免'
    assert not finished.get('pending_after_damage') and not finished.get('pending_save')
    assert finished['reaction_effect']['type'] == 'condition_damage_save_choice'
    assert finished['reaction_effect']['save']['ability'] == 'wis'
    assert finished['reaction_effect']['hazard']['condition_damage_save']['ended']
    terminal = await persisted()
    final = await exchange('resumed-expiry', other, endpoint, root)
    assert not final.get('pending_after_damage') and not final.get('reaction_prompt')
    landed = trap.public_expiry_rows(final)
    assert landed[0]['condition_damage_save']['ended']
    assert await exchange('exact-resumed-expiry', other, endpoint, root) == final
    assert await exchange('exact-final-choice', owner, '/reaction', req) == finished
    assert await persisted() == terminal
    return landed


@pytest.mark.parametrize('native_boss', ['legendary-cast'], indirect=True)
async def test_mapped_laughter_at_protection_deadline(client, db_session, native_boss, monkeypatch):
    b = native_boss
    # Exercise the supported remaining-distance path without enabling either
    # unresolved mapped-distance policy in production.
    mapped.set_rule(monkeypatch, 'remaining')
    await mapped.open_ward_descent(client, db_session, b)
    deadline_tick, deadline_round = await mapped.stage_clock_before_deadline(
        db_session, b, b.ward.id, 620, last_actor=b.rescuer.id)
    b.queues[6].extend([3, 4])
    await open_laughter(client, db_session, b, b.ward, b.ward, monkeypatch, indomitable=True)
    before = list(b.rolls)

    async def exchange(label, headers, endpoint='', payload=None, status=200):
        if payload is None:
            return await boss.get(client, b, label, headers)
        result = await boss.post(client, b, label, endpoint, headers, payload, status)
        if status == 200:
            trap.check_public(result)
        return result

    async def persisted():
        return await boss.state(db_session, b)

    row, = await resolve_deadline(exchange, persisted, b.combat, b.host, b.guest,
        b.ward, b.peer.id, 7, twice=True)
    assert row['damage_roll']['rolls'] == [3, 4] and row['fall_damage_distance_ft'] == 20
    assert world_tick(b.session) == deadline_tick and b.combat.round_number == deadline_round
    assert b.ward.hp_current == 81 and b.peer.hp_current == 94
    assert b.rescuer.spell_slots == {'1st': 1}
    assert 'prone' in b.ward.conditions and 'incapacitated' not in b.ward.conditions
    assert b.rolls == before + [(6, 3), (6, 4), (20, 10), (20, 7), (6, 1), (20, 19)]
    assert not any(b.queues.values())


@pytest.mark.parametrize('carried_fall', ['human-choice'], indirect=True)
@pytest.mark.parametrize('endpoint', ['/end-turn', '/ai-turn'])
async def test_saved_trap_laughter_at_protection_deadline(client, db_session, carried_fall, monkeypatch, endpoint):
    b = carried_fall
    b.queues[20].clear()
    for _ in range(9):
        previous_round = b.combat.round_number
        b.combat.round_number += 1
        await advance_combat_clock(db_session, b.session, b.combat, previous_round=previous_round)
    assert world_tick(b.session) == 9 and b.combat.entity_positions[b.first.id]['z'] == 120
    actors = {actor.id for actor in b.actors}
    last_id = b.caster.id if endpoint == '/end-turn' else next(
        row['character_id'] for row in b.combat.turn_order if row['character_id'] not in actors)
    last = next(row for row in b.combat.turn_order if row['character_id'] == last_id)
    b.combat.turn_order = [row for row in b.combat.turn_order if row is not last] + [last]
    b.combat.current_turn_index = len(b.combat.turn_order) - 1
    await db_session.commit()
    await open_laughter(client, db_session, b, b.caster, b.first, monkeypatch, indomitable=False)
    before = list(b.rolls)

    async def exchange(label, headers, endpoint='', payload=None, status=200):
        return await trap.request(client, b, label, b.url + endpoint, headers, payload, status)

    async def persisted():
        return await trap.persisted(db_session, b)

    first, second = await resolve_deadline(exchange, persisted, b.combat, b.owner, b.host,
        b.first, b.second.id, 6, endpoint=endpoint)
    assert b.decision.await_count == int(endpoint == '/ai-turn')
    assert [first['target_id'], second['target_id']] == [b.first.id, b.second.id]
    assert (b.first.hp_current, b.second.hp_current) == (24, 22)
    assert world_tick(b.session) == 10 and b.combat.round_number == 11
    assert b.caster.spell_slots == {'1st': 1}
    assert 'prone' in b.first.conditions and 'incapacitated' not in b.first.conditions
    assert b.rolls == before + [(20, 12), (20, 8), (6, 4)]
    assert not any(b.queues.values())
