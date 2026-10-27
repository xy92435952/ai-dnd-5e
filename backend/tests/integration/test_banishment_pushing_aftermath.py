"""Paid pushing roots recover Ready injuries and their Rebuke descendants."""
import asyncio
from copy import deepcopy

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_pushing_indomitable_hazards import pushing_battle, trip_battle, battle, prepare_hit  # noqa: F401
from tests.integration.test_pushing_ready_defenses import arm_ready, answer
from tests.integration.test_banishment_defense_recovery import mark_absent
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration
PHASES = ['hit_concentration', 'rebuke_precast', 'rebuke_save', 'rebuke_concentration']
CASES = [(phase, who, replace) for phase in PHASES for who in ['ward', 'source']
    for replace in ([False, True] if 'concentration' in phase else [False])]


async def human_ready_source(db, session, combat, *, spell=False, identity='archer'):
    """A real allied character can hold Ready and still make non-reaction saves."""
    scores = dict(str=14, dex=14, con=10, int=16, wis=10, cha=10)
    caster = Character(id=identity, session_id=session.id, user_id=session.user_id,
        name='Ready knight', race='Human', char_class='Fighter', subclass='Eldritch Knight', level=13,
        ability_scores=scores, derived={**calc_derived('Fighter', 13, scores, 'Eldritch Knight'), 'hp_max': 100},
        hp_current=100, class_resources={'indomitable_remaining': 2}, is_player=False,
        equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]},
        known_spells=['灼热射线'] if spell else [], spell_slots={'2nd': 1} if spell else {})
    db.add(caster)
    session.game_state = {**session.game_state,
        'enemies': [e for e in session.game_state['enemies'] if e['id'] != caster.id],
        'companion_ids': [*session.game_state.get('companion_ids', []), caster.id]}
    combat.turn_order = [{**entry, 'is_enemy': False, 'is_player': False} if entry.get('character_id') == caster.id
        else entry for entry in combat.turn_order]
    set_character_control(session, caster, user_id=session.user_id)
    await db.commit()
    return caster


async def stage(client, db, fixture, dice, phase):
    session, combat, hero, ward, headers, url, _ = fixture
    root = await prepare_hit(client, fixture, dice)
    await arm_ready(db, fixture)
    source = await human_ready_source(db, session, combat)
    combat.entity_positions = {**combat.entity_positions, source.id: {'x': 6, 'y': 8}}
    state = deepcopy(combat.turn_states[source.id])
    state['ready_action']['is_ranged'] = False
    combat.turn_states = {**combat.turn_states, source.id: state}
    await db.commit()
    dice(d20=[7], damage=[3])
    first = await post_with_ready_release(client, url, '/damage-roll', headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    defense = answer(combat, ward, first.json()['reaction_prompt'], 'decline')
    await db.refresh(ward)
    ward.known_spells = [] if phase == 'hit_concentration' else ['Hellish Rebuke']
    if phase == 'hit_concentration':
        ward.concentration = 'Bless'
    if phase == 'rebuke_concentration':
        source.concentration = 'Bless'
    await db.commit()
    dice(d20=[1], damage=[3])
    hit = await client.post(url+'/reaction', headers=headers, json=defense)
    assert hit.status_code == 200 and hit.json()['pending_pushing'], hit.text
    roots = [('/damage-roll', root), ('/reaction', defense)]
    reactor = ward
    key = 'pending_indomitable' if phase == 'hit_concentration' else 'pending_attack_reaction'
    await db.refresh(combat)
    pending = deepcopy(combat.turn_states[reactor.id][key])
    selected = answer(combat, reactor, pending, 'indomitable' if phase == 'hit_concentration' else 'hellish_rebuke')
    if phase in {'rebuke_save', 'rebuke_concentration'}:
        roots.append(('/reaction', selected))
        dice(d20=[20, 1] if phase == 'rebuke_concentration' else [1], damage=[4])
        paid = await client.post(url+'/reaction', headers=headers, json=selected)
        assert paid.status_code == 200 and paid.json()['pending_pushing'], paid.text
        await db.refresh(combat)
        reactor, key = source, 'pending_indomitable'
        pending = deepcopy(combat.turn_states[reactor.id][key])
        selected = answer(combat, reactor, pending, 'indomitable')
    for item in (hero, ward, source, combat):
        await db.refresh(item)
    assert combat.turn_states[source.id]['reaction_used']
    if 'concentration' in phase:
        assert pending['continuation']['kind'] == 'concentration'
    return dict(session=session, combat=combat, hero=hero, ward=ward, source=source, reactor=reactor,
        url=url, headers=headers, root=root, roots=roots, answer=selected, pending=pending, key=key,
        hp=[hero.hp_current, ward.hp_current, source.hp_current],
        slots=[deepcopy(e.spell_slots) for e in (hero, ward, source)],
        resources=[deepcopy(e.class_resources) for e in (hero, ward, source)],
        states=deepcopy(combat.turn_states), first=first.json())


async def leave(db, case, phase, who, replace):
    await mark_absent(db, case['session'], case['combat'], case[who])
    await remove_position(db, case['combat'], case[who].id)
    if 'concentration' in phase:
        if replace:
            from services.combat_concentration_effect_service import set_concentration_with_cleanup
            await db.refresh(case['session'])
            await set_concentration_with_cleanup(db, case['session'], case['reactor'], 'Web')
            await db.commit()
        else:
            case['answer']['reaction_type'] = 'decline'


async def verify(client, db, case, result, *, replace=False):
    assert not any(result.get(key) for key in ('pending_pushing', 'pending_movement', 'pending_save')), {
        key: result.get(key) for key in ('pending_pushing', 'pending_movement', 'pending_save', 'reaction_prompt')}
    for route, command in case['roots']:
        replay = await client.post(case['url']+route, headers=case['headers'], json=command)
        assert replay.status_code == 200 and not any(replay.json().get(key) for key in
            ('pending_pushing', 'pending_movement', 'pending_save')), replay.text
        if route == '/damage-roll':
            assert replay.json()['total_damage'] == case['first']['total_damage']
            assert replay.json()['damage_roll'] == case['first']['damage_roll']
    for index, entity in enumerate((case['hero'], case['ward'], case['source'])):
        await db.refresh(entity)
        assert entity.hp_current == case['hp'][index]
        assert entity.spell_slots == case['slots'][index]
        for key in ('indomitable_remaining', 'superiority_dice_remaining'):
            assert entity.class_resources.get(key) == case['resources'][index].get(key)
    await db.refresh(case['combat'])
    assert all(not state.get('pending_movement_continuation') for state in case['combat'].turn_states.values())
    for identity, state in case['states'].items():
        assert case['combat'].turn_states[identity].get('reaction_used') == state.get('reaction_used')


@pytest.mark.parametrize('phase,who,replace', CASES)
async def test_pushing_root_finishes_saved_ready_aftermath_after_absence(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, phase, who, replace):
    case = await stage(client, db_session, pushing_battle, combat_server_dice, phase)
    await leave(db_session, case, phase, who, replace)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=case['headers'])).json()
    prompt = snapshot['turn_states'][case['reactor'].id][case['key']]
    assert 'continuation' not in prompt
    one, two = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['headers'],
        json=case['answer']) for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    result = one.json()
    case['roots'].append(('/reaction', case['answer']))
    if phase == 'rebuke_precast' and who == 'source':
        # Cancelling the unpaid Ready injury's Rebuke leaves the reaction free.
        # The original pushing hit can still offer its own valid aftermath.
        prompt = result['reaction_prompt']
        assert prompt['attacker_id'] == case['hero'].id and prompt['resolution_stage'] == 'after_damage'
        close = answer(case['combat'], case['ward'], prompt, 'decline')
        done = await client.post(case['url']+'/reaction', headers=case['headers'], json=close)
        assert done.status_code == 200, done.text
        result = done.json()
        case['roots'].append(('/reaction', close))
    if 'concentration' in phase:
        assert bool(result['concentration_check'].get('cancelled')) == replace
        assert result['concentration_check']['d20'] == case['pending']['save_result']['d20']
    await verify(client, db_session, case, result, replace=replace)
    assert case[who].id not in case['combat'].entity_positions
    if 'concentration' in phase:
        assert case['reactor'].concentration == ('Web' if replace else None)


@pytest.mark.parametrize('reenter', [False, True])
@pytest.mark.parametrize('phase', ['shield', 'concentration'])
@pytest.mark.parametrize('who', ['source', 'ward', 'outer'])
async def test_nested_push_preserves_paid_spell_and_injury_after_absence(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, reenter, phase, who):
    from tests.integration.test_banishment_deep_rebuke import stage as deep_stage
    from tests.integration.test_banishment_nested_spells import find_rays
    case = await deep_stage(client, db_session, pushing_battle, combat_server_dice, monkeypatch,
        'pushing', phase, reenter=reenter)
    ward, source, combat = case['ward'], case['source'], case['combat']
    outer_hp = case['outer'].hp_current
    hero_resources = deepcopy(case['hero'].class_resources)
    await mark_absent(db_session, case['session'], combat, case[who])
    await remove_position(db_session, combat, case[who].id)
    if phase == 'concentration' and who == 'ward':
        ward.concentration = 'Web'
        await db_session.commit()
    if phase == 'concentration' and who == 'outer':
        combat_server_dice(d20=[15], damage=[5])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    command = {**case['answer'], 'reaction_type': 'decline' if phase == 'concentration' and who != 'ward'
        else 'indomitable' if phase == 'concentration' else 'shield'}
    one, two = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['headers'], json=command)
        for _ in range(2)))
    assert one.status_code == two.status_code == 200, (one.text, two.text)
    assert one.json() == two.json()
    assert not any(one.json().get(key) for key in ('pending_pushing', 'pending_save', 'pending_movement')), one.text
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    root = await client.post(case['url']+case['endpoint'], headers=case['headers'], json=case['root'])
    assert root.status_code == 200 and not root.json()['pending_pushing'], root.text
    assert root.json()['total_damage'] == case['first']['total_damage']
    assert root.json()['damage_roll'] == case['first']['damage_roll']
    for entity in (ward, source, case['outer'], case['hero'], combat):
        await db_session.refresh(entity)
    assert source.hp_current == case['hp'][0]
    assert ward.hp_current == case['hp'][1] - (20 if phase == 'concentration' and who == 'outer' else 0)
    assert case['outer'].hp_current == outer_hp
    assert source.spell_slots == case['slots'][0]
    assert ward.spell_slots['1st'] == case['slots'][1]['1st'] - int(phase == 'shield' and who == 'outer')
    assert ward.class_resources['indomitable_remaining'] == 2
    assert case['hero'].class_resources['superiority_dice_remaining'] == hero_resources['superiority_dice_remaining']
    if phase == 'concentration':
        assert ward.concentration == ('Web' if who == 'ward' else None)
        rays = find_rays(root.json())
        assert rays[0]['attack_roll'] == case['rays'][0]['attack_roll']
        assert sum(ray['damage'] for ray in rays) == (30 if who == 'outer' else 10)
    assert case[who].id not in combat.entity_positions
    assert all(not state.get('pending_movement_continuation') for state in combat.turn_states.values())
