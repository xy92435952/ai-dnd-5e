"""Melee spell hits consume one timed rider with the original spell receipt."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.absorb_elements_helpers import prime_absorb_rider
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def absorb_spell_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, _, body = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Fighter', 'Eldritch Knight', 10
    caster.derived = calc_derived('Fighter', 10, caster.ability_scores, 'Eldritch Knight')
    caster.cantrips = ['Shocking Grasp', 'Fire Bolt']
    caster.known_spells = ['Magic Missile']
    caster.conditions, caster.condition_durations, caster.class_resources = [], {}, {}
    prime_absorb_rider(caster, combat, 'lightning')
    body.update(spell_name='电击抓握', spell_level=0)
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return spell_battle


@pytest.mark.parametrize('kind', ['enemy', 'character'])
@pytest.mark.parametrize('defense', ['none', 'resistance', 'immunity', 'vulnerability', 'condition'])
@pytest.mark.parametrize('critical', [False, True])
async def test_melee_spell_hit_groups_rider_then_defends_once_and_replays(client, db_session,
        absorb_spell_battle, combat_server_dice, kind, defense, critical):
    session, caster, combat, headers, body = absorb_spell_battle
    defenses = ({'resistances': ['lightning']} if defense == 'resistance' else
        {'immunities': ['lightning']} if defense == 'immunity' else
        {'vulnerabilities': ['lightning']} if defense == 'vulnerability' else {})
    conditions = ['lightning_resistance'] if defense == 'condition' else []
    target = None
    if kind == 'character':
        target = Character(id=str(uuid4()), session_id=session.id, name='Spell target', is_player=False,
            char_class='Fighter', race='Human', level=1, hp_current=100, ability_scores=deepcopy(caster.ability_scores),
            derived={'hp_max': 100, 'ac': 10, **defenses}, conditions=conditions,
            condition_durations={}, class_resources={}, equipment={})
        db_session.add(target)
        session.game_state = {**session.game_state, 'companion_ids': [target.id]}
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 6, 'y': 5}}
        combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'name': target.name}]
        body['target_ids'] = [target.id]
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(**defenses, conditions=conditions)
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[20 if critical else 15], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200 and prepared.json()['attack_roll'] is None, prepared.text
    await db_session.refresh(caster)
    assert 'absorb_elements' in caster.class_resources  # The unpaid proposal has not rolled a hit.
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][caster.id]['pending_spell']['pending_spell_id'] == prepared.json()['pending_spell_id']
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    replies = await asyncio.gather(*(client.post(url + '/spell-confirm', headers=headers, json=request) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    assert result['dice_detail']['attack_roll']['hit']
    raw = 18 if critical else 9
    expected = (0 if defense == 'immunity' else raw // 2 if defense in {'resistance', 'condition'}
        else raw * 2 if defense == 'vulnerability' else raw)
    assert result['damage'] == expected  # Public damage is the actual HP event; raw dice remain below.
    assert result['target_state']['damage'] == expected and result['target_new_hp'] == 100 - expected
    assert len(result['target_state']['damage_components']) == 1
    detail = result['dice_detail']
    assert detail['absorb_elements']['damage'] == (6 if critical else 3)
    assert [r['rolls'] for r in detail['hit_rider_rolls']] == ([[3], [3]] if critical else [[3]])
    assert [c['damage'] for c in detail['damage_components']] == ([12, 6] if critical else [6, 3])
    assert result['turn_state']['war_magic_ready']
    await db_session.refresh(caster)
    assert 'absorb_elements' not in caster.class_resources
    assert 'absorb_elements' not in result['caster_state']['class_resources']
    assert caster.spell_slots == {'1st': 3}
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result


@pytest.mark.parametrize('mode', ['miss', 'ranged', 'automatic', 'legacy', 'same_turn'])
async def test_only_eligible_melee_hit_consumes_rider(client, db_session, absorb_spell_battle, combat_server_dice, mode):
    from services.combat_absorb_elements_service import apply_absorb_elements_state
    session, caster, combat, headers, body = absorb_spell_battle
    if mode == 'ranged': body.update(spell_name='火焰射线')
    if mode == 'automatic': body.update(spell_name='魔法飞弹', spell_level=1)
    if mode in {'legacy', 'same_turn'}:
        caster.class_resources = {}
        if mode == 'legacy': caster.class_resources = {'absorb_elements': {'damage_type': 'lightning', 'damage_dice': '1d6'}}
        else: apply_absorb_elements_state(caster, 'lightning', 1, combat=combat)
    await db_session.commit()
    saved = deepcopy(caster.class_resources['absorb_elements'])
    combat_server_dice(d20=[1 if mode == 'miss' else 15], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    done = await client.post(url + '/spell-confirm', headers=headers, json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert done.status_code == 200, done.text
    assert 'absorb_elements' not in done.json()['dice_detail']
    await db_session.refresh(caster)
    assert caster.class_resources['absorb_elements'] == saved
    if mode == 'miss': assert done.json()['damage'] == 0


@pytest.mark.parametrize('failure', ['before', 'after'])
async def test_spell_damage_rider_cost_and_receipt_commit_together(client, db_session, absorb_spell_battle,
        combat_server_dice, monkeypatch, failure):
    import api.combat.spell_rolls as endpoint
    session, caster, combat, headers, body = absorb_spell_battle
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[3])
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    original = endpoint.commit_revisioned
    async def failing(db, *args, **kwargs):
        if failure == 'before': await db.flush()
        else: await original(db, *args, **kwargs)
        raise RuntimeError('spell hit commit interrupted')
    monkeypatch.setattr(endpoint, 'commit_revisioned', failing)
    with pytest.raises(RuntimeError, match='spell hit commit interrupted'):
        await client.post(url + '/spell-confirm', headers=headers, json=request)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert ('absorb_elements' in caster.class_resources) == (failure == 'before')
    assert session.game_state['enemies'][0]['hp_current'] == (100 if failure == 'before' else 91)
    monkeypatch.setattr(endpoint, 'commit_revisioned', original)
    done = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['damage'] == 9, done.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == done.json()


async def test_spell_rider_pending_follows_current_multiplayer_controller(client, db_session,
        absorb_spell_battle, sample_user, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, caster, combat, host, body = absorb_spell_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    guest = User(id=str(uuid4()), username='absorb-spell-guest', password_hash='unused')
    db_session.add_all([guest,
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[3])
    prepared = await client.post(url + '/spell-roll', headers=host, json=body)
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    assert (await client.post(url + '/spell-confirm', headers=guest_headers, json=request)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, caster, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url + '/spell-confirm', headers=host, json=request)).status_code == 403
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert snapshot['turn_states'][caster.id]['pending_spell']['pending_spell_id'] == request['pending_spell_id']
    done = await client.post(url + '/spell-confirm', headers=guest_headers, json=request)
    assert done.status_code == 200 and done.json()['damage'] == 9, done.text
    assert done.json()['log_dice_result']['dice']['hit_rider_rolls'][0]['rolls'] == [3]
    assert (await client.post(url + '/spell-confirm', headers=guest_headers, json=request)).json() == done.json()
    await db_session.refresh(caster)
    assert 'absorb_elements' not in caster.class_resources
