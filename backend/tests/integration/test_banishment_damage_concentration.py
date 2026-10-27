"""Already-paid injuries survive absence while obsolete concentration windows close."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_active_concentration import concentration_battle, decision  # noqa: F401
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle  # noqa: F401
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.integration.test_incoming_attack_timing import ai_turn
from tests.integration.test_cross_character_ready import cross_ready  # noqa: F401
from tests.integration.test_commanders_strike import begin as command_begin

pytestmark = pytest.mark.integration


@pytest.fixture
def injury_battle(request, family):
    return request.getfixturevalue('concentration_battle' if family == 'active' else 'incoming_battle')


async def stage(client, db, battle, dice, family):
    if family == 'active':
        session, _, combat, headers, victim, source, _ = battle
        dice(d20=[10, 1], damage=[8])
        waiting, original = await roll_damage(client, battle)
        route = '/damage-roll'
    else:
        session, victim, combat, headers, _ = battle
        source = 'enemy'
        victim.char_class, victim.subclass, victim.level = 'Fighter', 'Champion', 10
        victim.derived = {**calc_derived('Fighter', 10, victim.ability_scores, 'Champion'), 'ac': 14, 'hp_max': 30}
        victim.class_resources = {'indomitable_remaining': 1}
        await db.commit()
        dice(d20=[12, 1], damage=[4])
        first = await ai_turn(client, battle)
        original = {'character_id': victim.id, 'combat_id': combat.id, 'target_id': 'enemy',
            'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'decline'}
        response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json=original)
        assert response.status_code == 200, response.text
        waiting, route = response.json(), '/reaction'
    assert waiting['pending_save']
    await db.refresh(victim)
    await db.refresh(combat)
    pending = deepcopy(combat.turn_states[victim.id]['pending_indomitable'])
    assert pending['continuation']['source'] == ('active_attack' if family == 'active' else 'incoming_hit')
    return {'session': session, 'combat': combat, 'headers': headers, 'victim': victim, 'source': source,
        'url': f'/game/combat/{session.id}', 'waiting': waiting, 'route': route, 'original': original,
        'answer': decision(victim, combat, pending), 'pending': pending, 'hp': victim.hp_current,
        'spell': victim.concentration}


async def absent(db, case, *, status='active', removed=True, concentration=None):
    await mark_absent(db, case['session'], case['combat'], case['victim'], status)
    case['victim'].concentration = concentration
    await db.commit()
    if removed:
        await remove_position(db, case['combat'], case['victim'].id)


async def assert_closed(client, db, case, response, *, concentration=None):
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['reaction_resolved'] and not result['pending_save'] and result['reaction_prompt'] is None
    check = result['concentration_check']
    assert check['cancelled'] and check['cancellation_reason'] == 'participant_absent'
    assert check['d20'] == case['pending']['save_result']['d20']
    assert not check.get('indomitable') and not result.get('dice_roll') and not check['broke']
    await db.refresh(case['victim'])
    await db.refresh(case['combat'])
    assert case['victim'].hp_current == case['hp']
    assert case['victim'].concentration == concentration
    assert case['victim'].class_resources['indomitable_remaining'] == 1
    assert not case['combat'].turn_states[case['victim'].id].get('pending_indomitable')
    root = await client.post(case['url']+case['route'], headers=case['headers'], json=case['original'])
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['target_state']['hp_current'] == case['hp']
    assert root.json()['target_state']['concentration'] == concentration
    assert root.json()['concentration_check']['cancelled']
    if case['route'] == '/damage-roll':
        assert root.json()['damage_rolls'] == case['waiting']['damage_rolls']
        assert root.json()['total_damage'] == case['waiting']['total_damage']
    else:
        for field in ('reaction_effect', 'dice_result', 'special_action'):
            if not case['waiting'].get(field):
                assert not root.json().get(field)
                continue
            incoming = root.json()[field]['incoming_attack']
            assert incoming['concentration_check']['cancelled']
            assert incoming['target_state']['concentration'] == concentration
            assert incoming['damage'] == case['waiting'][field]['incoming_attack']['damage']
    return result


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('kind', ['decline', 'indomitable'])
@pytest.mark.parametrize('removed', [False, True])
async def test_obsolete_save_closes_without_new_roll_or_cost(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, status, kind, removed):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await absent(db_session, case, status=status, removed=removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=case['headers'])).json()
    prompt = snapshot['turn_states'][case['victim'].id]['pending_indomitable']
    assert prompt['options'] == [] and prompt['can_react']
    assert prompt['cancelled_action'] == 'concentration'
    assert 'pending_active_aftermath' not in str(snapshot)
    body = {**case['answer'], 'reaction_type': kind}
    results = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['headers'], json=body) for _ in range(2)))
    await assert_closed(client, db_session, case, results[0])
    assert results[1].status_code == 200 and results[0].json() == results[1].json()


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('kind', ['decline', 'indomitable'])
async def test_new_spell_and_its_effect_are_not_cleared(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, kind):
    from services.combat_concentration_effect_service import track_concentration_condition
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await absent(db_session, case, concentration='Haste')
    await db_session.refresh(case['session'])
    enemies = deepcopy(case['session'].game_state['enemies'])
    enemies[0].update(conditions=['restrained'], condition_durations={'restrained': 10})
    track_concentration_condition(enemies[0], 'restrained', caster_id=case['victim'].id,
        spell_name='Haste', condition_preexisting=False)
    case['session'].game_state = {**case['session'].game_state, 'enemies': enemies}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    response = await client.post(case['url']+'/reaction', headers=case['headers'],
        json={**case['answer'], 'reaction_type': kind})
    await assert_closed(client, db_session, case, response, concentration='Haste')
    await db_session.refresh(case['session'])
    assert 'restrained' in case['session'].game_state['enemies'][0]['conditions']


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('kind', ['decline', 'indomitable'])
@pytest.mark.parametrize('who', ['victim', 'source'])
async def test_still_valid_concentration_must_finish_its_original_save(client, db_session, injury_battle,
        combat_server_dice, family, kind, who):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    if who == 'victim':
        await absent(db_session, case, concentration=case['spell'])
    else:
        await mark_absent(db_session, case['session'], case['combat'], case['source'])
    combat_server_dice(d20=[20])
    response = await client.post(case['url']+'/reaction', headers=case['headers'],
        json={**case['answer'], 'reaction_type': kind})
    assert response.status_code == 200, response.text
    assert not response.json()['concentration_check'].get('cancelled')
    assert not response.json()['pending_save']
    await db_session.refresh(case['victim'])
    assert case['victim'].hp_current == case['hp']
    assert case['victim'].concentration == (case['spell'] if kind == 'indomitable' else None)
    assert case['victim'].class_resources['indomitable_remaining'] == (0 if kind == 'indomitable' else 1)


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_commit_failure_retry_preserves_the_paid_hit(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, fault):
    from services import combat_active_aftermath_service as active, combat_concentration_decision_service as incoming
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await absent(db_session, case)
    module = active if family == 'active' else incoming
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if fault == 'after':
            await original(db, session, **kwargs)
        raise RuntimeError('absence concentration commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    with pytest.raises(RuntimeError, match='absence concentration commit fault'):
        await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(case['victim'])
    await db_session.refresh(case['combat'])
    assert case['victim'].hp_current == case['hp']
    assert bool(case['combat'].turn_states[case['victim'].id].get('pending_indomitable')) == (fault == 'before')
    response = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await assert_closed(client, db_session, case, response)


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('field', ['target_id', 'pending_spell_id', 'combat_id', 'pending_reaction_id', 'indomitable_die'])
async def test_cancellation_keeps_original_request_validation(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, field):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await absent(db_session, case)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    wrong = {**case['answer'], field: 'other' if field == 'indomitable_die' else str(uuid4())}
    response = await client.post(case['url']+'/reaction', headers=case['headers'], json=wrong)
    assert response.status_code == (400 if field == 'indomitable_die' else 409), response.text
    await db_session.refresh(case['combat'])
    assert case['combat'].turn_states[case['victim'].id]['pending_indomitable']['pending_reaction_id'] == case['answer']['pending_reaction_id']
    response = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await assert_closed(client, db_session, case, response)


@pytest.mark.parametrize('family', ['active', 'incoming'])
async def test_only_current_controller_can_close_or_replay(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, sample_user, family):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from api.combat._shared import _broadcast_combat
    from models import User, SessionMember
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await absent(db_session, case)
    session, actor, combat, host = case['session'], case['victim'], case['combat'], case['headers']
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='damage-concentration-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert 'pending_indomitable' not in str((await client.get(case['url'], headers=host)).json())
    view = (await client.get(case['url'], headers=auth)).json()
    assert view['turn_states'][actor.id]['pending_indomitable']['cancelled_action'] == 'concentration'
    assert (await client.post(case['url']+'/reaction', headers=host, json=case['answer'])).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pending_indomitable' not in str(data) for uid, data in events if uid == sample_user.id)
    assert any('cancelled_action' in str(data) for uid, data in events if uid == guest.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(case['url']+'/reaction', headers=auth, json=case['answer'])
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    assert (await client.post(case['url']+'/reaction', headers=auth, json=case['answer'])).json() == result.json()
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=auth, json=case['answer'])).status_code == 403
    assert (await client.post(case['url']+'/reaction', headers=host, json=case['answer'])).status_code == 200


@pytest.mark.parametrize('kind', ['decline', 'indomitable'])
async def test_commanded_attack_parent_keeps_damage_and_paid_resources(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, kind):
    session, victim, attacker, combat, _, host, guest = cross_ready
    url, command, attack, _ = await command_begin(client, db_session, cross_ready, mode='concentration')
    combat_server_dice(d20=[15, 1], damage=[4, 3])
    hit = await client.post(url+'/reaction', headers=guest, json=attack)
    assert hit.status_code == 200 and hit.json()['pending_save'], hit.text
    await db_session.refresh(victim)
    await db_session.refresh(combat)
    hp = victim.hp_current
    prompt = combat.turn_states[victim.id]['pending_indomitable']
    case = {'session': session, 'combat': combat, 'victim': victim}
    await absent(db_session, case)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=host, json=decision(victim, combat, prompt, kind))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    await db_session.refresh(victim)
    await db_session.refresh(combat)
    assert victim.hp_current == hp and victim.class_resources['indomitable_remaining'] == 1
    assert victim.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[attacker.id]['reaction_used']
    root = await client.post(url+'/reaction', headers=guest, json=attack)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    incoming = root.json()['reaction_effect']['incoming_attack']
    assert incoming['concentration_check']['cancelled'] and incoming['target_state']['hp_current'] == hp
    assert incoming['damage'] == hit.json()['reaction_effect']['incoming_attack']['damage']
    parent = await client.post(url+'/maneuver', headers=host, json=command)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text


@pytest.mark.parametrize('first', ['target', 'source'])
async def test_two_obsolete_saves_finish_without_losing_the_other_wait(client, db_session,
        concentration_battle, combat_server_dice, monkeypatch, first):
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    session, _, combat, headers, ward, actor, _ = concentration_battle
    apply_armor_of_agathys_to_character(ward, spell_level=2)
    actor.concentration, actor.class_resources = 'Bless', {'indomitable_remaining': 1}
    actor.derived = {**actor.derived, 'resistances': ['cold']}
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8])
    waiting, original = await roll_damage(client, concentration_battle)
    for victim in (ward, actor):
        await absent(db_session, {'session': session, 'combat': combat, 'victim': victim})
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    url = f'/game/combat/{session.id}'
    for index, victim in enumerate([ward, actor] if first == 'target' else [actor, ward]):
        view = (await client.get(url, headers=headers)).json()
        prompt = view['turn_states'][victim.id]['pending_indomitable']
        done = await client.post(url+'/reaction', headers=headers, json=decision(victim, combat, prompt))
        assert done.status_code == 200, done.text
        assert done.json()['pending_save'] == (index == 0)
    root = (await client.post(url+'/damage-roll', headers=headers, json=original)).json()
    assert root['damage_rolls'] == waiting['damage_rolls'] and not root['pending_save']
    assert root['concentration_check']['cancelled']
    assert root['target_state']['retaliation']['concentration_check']['cancelled']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert actor.hp_current == 25 and ward.hp_current == 30
    assert actor.class_resources['indomitable_remaining'] == ward.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('family', ['active', 'incoming'])
@pytest.mark.parametrize('mode', ['new_turn', 'not_absent'])
async def test_changed_turn_or_unrelated_spell_mismatch_still_rejected(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family, mode):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    if mode == 'new_turn':
        await absent(db_session, case)
        await db_session.refresh(case['combat'])
        case['combat'].round_number += 1
    else:
        case['victim'].concentration = 'Haste'
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    response = await client.post(case['url']+'/reaction', headers=case['headers'],
        json={**case['answer'], 'reaction_type': 'decline'})
    assert response.status_code == 409, response.text
    await db_session.refresh(case['victim'])
    await db_session.refresh(case['combat'])
    assert case['victim'].hp_current == case['hp']
    assert case['victim'].class_resources['indomitable_remaining'] == 1
    assert case['combat'].turn_states[case['victim'].id]['pending_indomitable']


@pytest.mark.parametrize('family', ['active', 'incoming'])
async def test_obsolete_request_can_close_after_indomitable_resource_is_gone(client, db_session, injury_battle,
        combat_server_dice, monkeypatch, family):
    case = await stage(client, db_session, injury_battle, combat_server_dice, family)
    await absent(db_session, case)
    case['victim'].class_resources = {**case['victim'].class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    response = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    assert response.status_code == 200 and response.json()['concentration_check']['cancelled'], response.text
    await db_session.refresh(case['victim'])
    assert case['victim'].class_resources['indomitable_remaining'] == 0
    assert case['victim'].hp_current == case['hp']
