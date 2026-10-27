"""Riposte and armor retaliation keep both paid injuries while their parents resume."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_riposte_protection import prepare, choice
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


async def stage(client, db, battle, dice, parent):
    session, actor, target, combat, move, host, guest = battle
    url, original, attack, guard = await prepare(client, db, battle, dice, parent=parent, mode='both_target_first')
    actor.concentration = target.concentration = 'Bless'
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.known_spells = target.known_spells = []
    target.class_resources = {**target.class_resources, 'temporary_hp': 5,
        'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    await db.commit()
    before = await client.post(url+'/reaction', headers=host, json=attack)
    assert before.status_code == 200 and before.json()['awaiting_attack'], before.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][guard.id]['pending_protection']
    defense = choice(guard, combat, prompt, 'decline')
    dice(d20=[15, 1, 1], damage=[4, 3])
    paid = await client.post(url+'/reaction', headers=guest, json=defense)
    assert paid.status_code == 200 and paid.json()['pending_save'], paid.text
    for item in (session, actor, target, combat):
        await db.refresh(item)
    prompts = {c.id: deepcopy(combat.turn_states[c.id]['pending_indomitable']) for c in (actor, target)}
    roots = [('/reaction', attack, host), ('/reaction', defense, guest)]
    roots += [('/move', move, host)] if parent == 'move' else [
        ('/reaction', original['attack'], guest), ('/maneuver', original['body'], host)]
    return dict(url=url, prompts=prompts, roots=roots, paid=paid.json(),
        hp=(actor.hp_current, target.hp_current), resources=(deepcopy(actor.class_resources), deepcopy(target.class_resources)),
        slots=(deepcopy(actor.spell_slots), deepcopy(target.spell_slots)), states=deepcopy(combat.turn_states))


@pytest.mark.parametrize('parent', ['move', 'command'])
@pytest.mark.parametrize('gone', ['actor', 'target'])
@pytest.mark.parametrize('absent_first', [False, True])
async def test_two_riposte_concentration_choices_preserve_damage_and_all_parents(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, parent, gone, absent_first):
    session, actor, target, combat, _, host, guest = cross_ready
    case = await stage(client, db_session, cross_ready, combat_server_dice, parent)
    absent = actor if gone == 'actor' else target
    present = target if gone == 'actor' else actor
    await mark_absent(db_session, session, combat, absent)
    absent.concentration = 'Web'
    await db_session.commit()
    await remove_position(db_session, combat, absent.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    closed = []
    for owner in ([absent, present] if absent_first else [present, absent]):
        auth = host if owner.id == actor.id else guest
        denied = guest if owner.id == actor.id else host
        body = choice(owner, combat, case['prompts'][owner.id], 'indomitable' if owner is absent else 'decline')
        view = (await client.get(case['url'], headers=auth)).json()['turn_states'][owner.id]['pending_indomitable']
        if owner is absent:
            assert not view['options'] and view['cancelled_action'] == 'concentration'
        assert (await client.post(case['url']+'/reaction', headers=denied, json=body)).status_code == 403
        a, b = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=auth, json=body) for _ in range(2)))
        assert a.status_code == b.status_code == 200, (a.text, b.text)
        assert a.json() == b.json()
        check = a.json()['concentration_check']
        assert check['d20'] == case['prompts'][owner.id]['save_result']['d20']
        assert bool(check.get('cancelled')) is (owner is absent)
        assert bool(check['broke']) is (owner is present)
        closed.append((body, auth))
    for item in (actor, target, combat):
        await db_session.refresh(item)
    assert (actor.hp_current, target.hp_current) == case['hp']
    assert absent.concentration == 'Web' and present.concentration is None
    assert absent.id not in combat.entity_positions
    assert (actor.spell_slots, target.spell_slots) == case['slots']
    for owner, original in zip((actor, target), case['resources']):
        for key in ('indomitable_remaining', 'superiority_dice_remaining', 'temporary_hp'):
            assert owner.class_resources.get(key) == original.get(key)
        assert combat.turn_states[owner.id].get('reaction_used') == case['states'][owner.id].get('reaction_used')
    assert not any('pending_indomitable' in s or 'pending_movement_continuation' in s for s in combat.turn_states.values())
    before_replays = deepcopy(combat.entity_positions), deepcopy(combat.turn_states)
    for route, body, auth in [*case['roots'], *(('/reaction', body, auth) for body, auth in closed)]:
        replay = await client.post(case['url']+route, headers=auth, json=body)
        assert replay.status_code == 200, replay.text
        assert not any(replay.json().get(key) for key in ('pending_save', 'pending_movement', 'awaiting_attack'))
    await db_session.refresh(combat)
    assert (combat.entity_positions, combat.turn_states) == before_replays
