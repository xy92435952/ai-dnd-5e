"""Commanded attacks and active misses retain paid children across absence."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_active_riposte import riposte_battle, begin as riposte_begin  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle  # noqa: F401
from tests.integration.test_cross_character_ready import cross_ready  # noqa: F401
from tests.integration.test_commanders_strike import begin as command_begin, choice
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


@pytest.fixture
def parent_battle(request, family):
    return request.getfixturevalue('cross_ready' if family == 'command' else 'riposte_battle')


async def stage(client, db, battle, dice, family, phase):
    if family == 'command':
        session, caster, target, combat, _, host, guest = battle
        url, root, attack, _ = await command_begin(client, db, battle, mode='rebuke')
        roots = [('/maneuver', host, root), ('/reaction', guest, attack)]
        attack_headers = guest
    else:
        session, _, combat, host, target, caster, root = battle
        guest = host
        caster.known_spells, caster.spell_slots = ['Hellish Rebuke'], {'1st': 2}
        await db.commit()
        url, _, attack = await riposte_begin(client, battle, dice)
        roots = [('/attack-roll', host, root), ('/reaction', host, attack)]
        attack_headers = host
    if phase == 'concentration':
        await db.refresh(target)
        target.concentration = 'Bless'
        await db.commit()
    dice(d20=[15], damage=[3])
    hit = await client.post(url+'/reaction', headers=attack_headers, json=attack)
    assert hit.status_code == 200 and hit.json()['pending_save'], hit.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][caster.id]['pending_attack_reaction']
    rebuke = choice(caster, combat, prompt, 'hellish_rebuke')
    answer, owner, reactor = rebuke, host, caster
    if phase != 'precast':
        dice(d20=[20, 1] if phase == 'concentration' else [1], damage=[4])
        paid = await client.post(url+'/reaction', headers=host, json=rebuke)
        assert paid.status_code == 200 and paid.json()['pending_save'], paid.text
        prompt = (await client.get(url, headers=guest)).json()['turn_states'][target.id]['pending_indomitable']
        answer, owner, reactor = choice(target, combat, prompt, 'indomitable'), guest, target
        roots.append(('/reaction', host, rebuke))
    for item in (caster, target, combat):
        await db.refresh(item)
    pending = deepcopy(combat.turn_states[reactor.id][
        'pending_attack_reaction' if phase == 'precast' else 'pending_indomitable'])
    if phase == 'concentration':
        assert pending['continuation']['kind'] == 'concentration'
    return dict(session=session, combat=combat, caster=caster, target=target, roots=roots,
        url=url, answer=answer, owner=owner, reactor=reactor, host=host, guest=guest,
        hp=(caster.hp_current, target.hp_current), slots=deepcopy(caster.spell_slots),
        resources=deepcopy(target.class_resources), states=deepcopy(combat.turn_states), pending=pending)


@pytest.mark.parametrize('family', ['command', 'active_riposte'])
@pytest.mark.parametrize('phase', ['precast', 'save', 'concentration'])
@pytest.mark.parametrize('who', ['caster', 'target'])
async def test_absent_rebuke_closes_command_and_missed_attack_roots(client, db_session, parent_battle,
        combat_server_dice, monkeypatch, family, phase, who):
    case = await stage(client, db_session, parent_battle, combat_server_dice, family, phase)
    session, combat, target, caster = (case[k] for k in ('session', 'combat', 'target', 'caster'))
    absent = case[who]
    await mark_absent(db_session, session, combat, absent)
    await remove_position(db_session, combat, absent.id)
    if phase == 'concentration':
        if who == 'target':
            target.concentration = 'Web'
            await db_session.commit()
        else:
            case['answer']['reaction_type'] = 'decline'
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    if family == 'command':
        other = case['guest'] if case['owner'] == case['host'] else case['host']
        denied = await client.post(case['url']+'/reaction', headers=other, json=case['answer'])
        assert denied.status_code == 403, denied.text
    replies = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['owner'],
        json=case['answer']) for _ in range(2)))
    assert replies[0].status_code == replies[1].status_code == 200, (replies[0].text, replies[1].text)
    assert replies[0].json() == replies[1].json()
    assert not replies[0].json().get('pending_save') and not replies[0].json().get('pending_riposte')
    assert 'continuation' not in str(replies[0].json().get('reaction_prompt'))
    if phase == 'concentration':
        check = replies[0].json()['concentration_check']
        assert check['d20'] == case['pending']['save_result']['d20']
        assert bool(check.get('cancelled')) == (who == 'target')
    for route, headers, body in case['roots']:
        replay = await client.post(case['url']+route, headers=headers, json=body)
        assert replay.status_code == 200, replay.text
        assert not replay.json().get('pending_save') and not replay.json().get('pending_riposte'), replay.text
    for item in (caster, target, combat):
        await db_session.refresh(item)
    assert (caster.hp_current, target.hp_current) == case['hp']
    assert caster.spell_slots == case['slots']
    for key in ('indomitable_remaining', 'superiority_dice_remaining'):
        assert target.class_resources.get(key) == case['resources'].get(key)
    if phase == 'concentration':
        assert target.concentration == ('Web' if who == 'target' else None)
    assert absent.id not in combat.entity_positions
    for actor_id, state in case['states'].items():
        assert combat.turn_states[actor_id].get('reaction_used') == state.get('reaction_used')
