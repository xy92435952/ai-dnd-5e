"""Deep Ready rays and Rebuke return to normal and pushing movement roots."""
import asyncio
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from tests.integration.test_ready_move_defenses import maneuver_battle, trip_battle, battle, setup_chain, answer  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, prepare_hit  # noqa: F401
from tests.integration.test_pushing_ready_defenses import nested_setup
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_banishment_nested_spells import find_rays
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.fixture
def deep_battle(request, family):
    return request.getfixturevalue('pushing_battle' if family == 'pushing' else 'maneuver_battle')


async def stage(client, db, fixture, dice, monkeypatch, family, phase, *, reenter=True):
    session, combat, hero, outer, headers, *_ = fixture
    if family == 'pushing':
        root = await prepare_hit(client, fixture, dice)
        carrier, ward, _ = await nested_setup(db, fixture, monkeypatch, reenter=reenter)
        mover = outer if reenter else carrier
        url, endpoint, identity = fixture[5], '/damage-roll', 'archer'
    else:
        url, root, endpoint, ward, identity, _, _, _ = await setup_chain(client, db, fixture, reenter=True)
        outer = hero
        mover = outer
    source = await human_ready_source(db, session, combat, spell=True, identity=identity)
    ward.known_spells, ward.spell_slots, ward.concentration = ['Hellish Rebuke'], {'1st': 3}, None
    if phase in {'shield', 'concentration'}:
        ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 13
        ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, 'Eldritch Knight'), 'hp_max': 100, 'ac': 15}
        ward.class_resources = {'indomitable_remaining': 2}
        ward.known_spells = ['Shield'] if phase == 'shield' else []
        ward.concentration = 'Bless' if phase == 'concentration' else None
    set_character_control(session, ward, user_id=session.user_id)
    name, level, slot = ('魔法飞弹', 1, '1st') if phase == 'shield' else ('灼热射线', 2, '2nd')
    source.concentration = build_ready_spell_concentration_name(name)
    source.known_spells, source.spell_slots = [name], {slot: 1}
    if phase == 'bardic':
        source.class_resources = {**source.class_resources, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    ready = build_ready_spell_payload(actor_id=source.id, actor_name=source.name, target_id=ward.id,
        target_name=ward.name, spell_name=name, spell_level=level,
        slot_already_consumed=True, slot_key=slot, slots_remaining=1)
    ready['character_level'] = source.level
    combat.turn_states = {**combat.turn_states, source.id: {'action_used': True, 'ready_action': ready}}
    await db.commit()
    dice(d20=[15, 1] if phase == 'concentration' else [15], damage=[5])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    for entity in (session, combat, source, ward, hero, outer):
        await db.refresh(entity)
    assert combat.turn_states[mover.id]['pending_movement_continuation']['depth'] == (2 if reenter else 1)
    key = 'pending_indomitable' if phase == 'concentration' else 'pending_attack_reaction'
    prompt = deepcopy(combat.turn_states[ward.id][key])
    if phase in {'precast', 'save', 'bardic'}:
        assert prompt['resolution_stage'] == 'after_damage'
    assert source.concentration is None and combat.turn_states[source.id]['reaction_used']
    rebuke = answer(combat, ward, prompt,
        'shield' if phase == 'shield' else 'indomitable' if phase == 'concentration' else 'hellish_rebuke')
    roots = [(endpoint, root)]
    selected, reactor = rebuke, ward
    if phase in {'save', 'bardic'}:
        dice(d20=[1], damage=[4])
        paid = await client.post(url+'/reaction', headers=headers, json=rebuke)
        assert paid.status_code == 200 and paid.json()['pending_movement'], paid.text
        roots.append(('/reaction', rebuke))
        await db.refresh(combat)
        reactor, key = source, 'pending_reaction_save' if phase == 'bardic' else 'pending_indomitable'
        prompt = deepcopy(combat.turn_states[reactor.id][key])
        selected = answer(combat, reactor, prompt, 'bardic_reaction_save' if phase == 'bardic' else 'indomitable')
    for entity in (source, ward, combat):
        await db.refresh(entity)
    return dict(session=session, combat=combat, hero=hero, outer=outer, source=source, ward=ward,
        url=url, endpoint=endpoint, root=root, roots=roots, headers=headers, answer=selected, reactor=reactor,
        key=key, pending=prompt, hp=(source.hp_current, ward.hp_current),
        slots=(deepcopy(source.spell_slots), deepcopy(ward.spell_slots)),
        resources=deepcopy(source.class_resources), states=deepcopy(combat.turn_states),
        rays=deepcopy(find_rays(first.json())), first=first.json())


@pytest.mark.parametrize('family', ['normal', 'pushing'])
@pytest.mark.parametrize('phase', ['precast', 'save', 'bardic'])
@pytest.mark.parametrize('who', ['source', 'ward', 'outer'])
async def test_deep_rebuke_absence_preserves_paid_ray_and_closes_all_parents(client, db_session, deep_battle,
        combat_server_dice, monkeypatch, family, phase, who):
    case = await stage(client, db_session, deep_battle, combat_server_dice, monkeypatch, family, phase)
    gone = case[who]
    await mark_absent(db_session, case['session'], case['combat'], gone)
    await remove_position(db_session, case['combat'], gone.id)
    command = case['answer']
    if who == 'outer':
        if phase == 'precast':
            # Only the mover left; the real ray source and victim can still
            # perform this valid reaction, paying once before their saved save.
            combat_server_dice(d20=[1], damage=[4])
        else:
            command = {**command, 'reaction_type': 'decline'}
            combat_server_dice(d20=[15], damage=[5])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    one, two = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['headers'],
        json=command) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    result = one.json()
    case['roots'].append(('/reaction', command))
    if result.get('pending_save') and phase in {'precast', 'bardic'} and who == 'outer':
        prompt = (await client.get(case['url'], headers=case['headers'])).json()['turn_states'][case['source'].id]['pending_indomitable']
        command = answer(case['combat'], case['source'], prompt, 'decline')
        combat_server_dice(d20=[15], damage=[5])
        done = await client.post(case['url']+'/reaction', headers=case['headers'], json=command)
        assert done.status_code == 200, done.text
        result = done.json()
        case['roots'].append(('/reaction', command))
    assert not any(result.get(key) for key in ('pending_save', 'pending_movement', 'pending_pushing')), result
    for entity in (case['source'], case['ward'], case['combat']):
        await db_session.refresh(entity)
    assert case['source'].hp_current == case['hp'][0] - (8 if who == 'outer' else 0)
    assert case['ward'].hp_current == case['hp'][1] - (20 if who == 'outer' else 0)
    expected_slots = deepcopy(case['slots'])
    if who == 'outer' and phase == 'precast':
        expected_slots[1]['1st'] -= 1
    assert (case['source'].spell_slots, case['ward'].spell_slots) == expected_slots
    for key in ('indomitable_remaining', 'bardic_inspiration'):
        assert case['source'].class_resources.get(key) == case['resources'].get(key)
    assert gone.id not in case['combat'].entity_positions
    assert not any(state.get('pending_movement_continuation') or state.get('pending_ready_spell_hit')
        for state in case['combat'].turn_states.values())
    for identity, state in case['states'].items():
        expected = True if who == 'outer' and phase == 'precast' and identity == case['ward'].id else state.get('reaction_used')
        assert case['combat'].turn_states[identity].get('reaction_used') == expected
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    before = deepcopy(case['combat'].turn_states), deepcopy(case['combat'].entity_positions)
    for endpoint, body in case['roots']:
        replay = await client.post(case['url']+endpoint, headers=case['headers'], json=body)
        assert replay.status_code == 200 and not any(replay.json().get(key) for key in
            ('pending_save', 'pending_movement', 'pending_pushing')), replay.text
        if endpoint == case['endpoint']:
            rays = find_rays(replay.json())
            assert rays[0]['attack_roll'] == case['rays'][0]['attack_roll']
            assert rays[0]['damage'] == 10 and sum(ray['damage'] for ray in rays) == (30 if who == 'outer' else 10)
    await db_session.refresh(case['combat'])
    assert (case['combat'].turn_states, case['combat'].entity_positions) == before
