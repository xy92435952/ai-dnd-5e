"""Every existing Shield entry spends the selected level and replays that choice."""
import asyncio

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from services.dnd_rules import calc_derived
from tests.integration.test_active_hit_confirmation import hit_battle, attack  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare as prepare_ready
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_reaction_move_defenses import prepare as prepare_move, arm_passenger_ready_weapon
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def set_slots(db, ward, mode):
    # A high-level knight can legally spend its fourth-level slots on Shield.
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 19
    ward.derived = {**calc_derived('Fighter', 19, ward.ability_scores, 'Eldritch Knight'), 'ac': 15, 'hp_max': 100}
    ward.known_spells = ['Shield']
    ward.spell_slots = {'1st': 0 if mode == 'fallback' else 3, '4th': 1}
    await db.commit()


async def choose_and_check(client, db, url, headers, combat, ward, mode):
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    options = [o for o in prompt['options'] if o['type'] == 'shield']
    assert [o['spell_slot_level'] for o in options] == ([4] if mode == 'fallback' else [1, 4])
    request = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': prompt['pending_reaction_id']}
    if mode == 'explicit':
        request['spell_slot_level'] = 4
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    level = 1 if mode == 'legacy' else 4
    assert result['reaction_effect']['slot_level'] == level
    assert result['reaction_effect']['slot_used'] == ('1st' if level == 1 else '4th')
    if result['reaction_effect'].get('new_ac') is not None:
        assert result['reaction_effect']['new_ac'] == prompt['player_ac'] + 5
    await db.refresh(ward)
    await db.refresh(combat)
    assert ward.spell_slots == {'1st': 2 if mode == 'legacy' else 0 if mode == 'fallback' else 3,
        '4th': 1 if mode == 'legacy' else 0}
    assert ward.conditions.count('shield_spell') == 1
    assert ward.condition_durations['shield_spell']['spell_level'] == level
    assert combat.turn_states[ward.id]['reaction_used']
    assert (await client.post(url + '/reaction', headers=headers, json={**request, 'spell_slot_level': 2})).status_code == 409
    return result


@pytest.mark.parametrize('mode', ['explicit', 'fallback', 'legacy'])
async def test_active_weapon_shield_slot(client, db_session, hit_battle, combat_server_dice, mode):
    session, _, combat, headers, ward, _, body = hit_battle
    await set_slots(db_session, ward, mode)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await attack(client, hit_battle)
    assert waiting['pending_defense']
    url = f'/game/combat/{session.id}'
    done = await choose_and_check(client, db_session, url, headers, combat, ward, mode)
    assert done['reaction_effect']['hit_blocked']
    replay = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    assert not replay['pending_defense'] and not replay['hit']


async def test_active_weapon_replay_uses_current_shield_slots(client, db_session, hit_battle, recorded_dice):
    session, _, combat, headers, ward, attacker, request = hit_battle
    await set_slots(db_session, ward, 'explicit')
    queue, rolls = recorded_dice
    queue(d20=[10])
    original = await attack(client, hit_battle)
    prompt = original['reaction_prompt']
    assert original['pending_defense']
    assert [option['spell_slot_level'] for option in prompt['options']] == [1, 4]
    assert rolls == [(20, 10)]

    # Restore current resource values while retaining the original attack.
    await db_session.refresh(ward)
    ward.spell_slots = {'1st': 3, '4th': 0}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    board = (await client.get(url, headers=headers)).json()
    current = board['turn_states'][ward.id]['pending_attack_reaction']
    assert current['pending_reaction_id'] == prompt['pending_reaction_id']
    assert [option['spell_slot_level'] for option in current['options']] == [1]
    replay = await client.post(url + '/attack-roll', headers=headers, json=request)
    assert replay.status_code == 200, replay.text
    replay = replay.json()
    assert replay['pending_attack_id'] == original['pending_attack_id']
    assert replay['d20'] == original['d20'] and replay['pending_defense']
    assert replay['reaction_prompt']['pending_reaction_id'] == current['pending_reaction_id']
    assert replay['reaction_prompt']['options'] == current['options']

    choice = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': current['pending_reaction_id']}
    refused = await client.post(url + '/reaction', headers=headers, json={**choice, 'spell_slot_level': 4})
    assert refused.status_code == 409, refused.text
    accepted = await client.post(url + '/reaction', headers=headers, json={**choice, 'spell_slot_level': 1})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['reaction_effect']['hit_blocked']
    done = (await client.post(url + '/attack-roll', headers=headers, json=request)).json()
    assert not done['hit'] and not done['pending_defense'] and not done['reaction_prompt']
    assert done['d20'] == original['d20'] and rolls == [(20, 10)]
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots == {'1st': 2, '4th': 0}
    assert combat.turn_states[attacker.id]['attacks_made'] == 1


@pytest.mark.parametrize('mode', ['explicit', 'fallback', 'legacy'])
async def test_active_spell_shield_slot(client, db_session, shield_battle, combat_server_dice, mode):
    _, _, combat, headers, _, ward = shield_battle
    await set_slots(db_session, ward, mode)
    combat_server_dice(d20=[10], damage=[3])
    url, body, waiting = await start(client, shield_battle)
    assert waiting['pending_defense']
    done = await choose_and_check(client, db_session, url, headers, combat, ward, mode)
    assert done['reaction_effect']['hit_blocked']
    assert not (await client.post(url + '/spell-confirm', headers=headers, json=body)).json()['pending_defense']


@pytest.mark.parametrize('mode', ['explicit', 'fallback', 'legacy'])
@pytest.mark.parametrize('missile', [False, True])
async def test_ai_spell_shield_slot(client, db_session, ai_shield_battle, combat_server_dice, mode, missile):
    session, combat, headers, ward, decision = ai_shield_battle
    await set_slots(db_session, ward, mode)
    if missile:
        decision.return_value['action_name'] = '魔法飞弹'
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    done = await choose_and_check(client, db_session, url, headers, combat, ward, mode)
    assert done['reaction_effect']['spell_blocked' if missile else 'hit_blocked']
    assert decision.await_count == 1


@pytest.mark.parametrize('mode', ['explicit', 'fallback', 'legacy'])
@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
async def test_readied_spell_shield_slot(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, mode, caster_kind, missile):
    _, _, combat, headers, _, ward = shield_battle
    url, move, _ = await prepare_ready(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=missile)
    await db_session.refresh(ward)
    await set_slots(db_session, ward, mode)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    done = await choose_and_check(client, db_session, url, headers, combat, ward, mode)
    assert done['reaction_effect']['spell_blocked' if missile else 'hit_blocked']
    assert not done['pending_movement']
    assert not (await client.post(url + '/move', headers=headers, json=move)).json()['pending_movement']


@pytest.mark.parametrize('mode', ['explicit', 'fallback', 'legacy'])
async def test_incoming_weapon_shield_slot(client, db_session, maneuver_battle, combat_server_dice, mode):
    _, combat, _, _, headers, _, _ = maneuver_battle
    url, _, move, ward, source = await prepare_move(client, db_session, maneuver_battle)
    await arm_passenger_ready_weapon(db_session, maneuver_battle, ward, source)
    await set_slots(db_session, ward, mode)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await client.post(url + '/reaction', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    done = await choose_and_check(client, db_session, url, headers, combat, ward, mode)
    assert not done['pending_movement']
    assert ward.hp_current == 100


async def test_stale_slot_choice_can_refresh_and_choose_again_without_spending_another_slot(client,
        db_session, shield_battle, combat_server_dice):
    _, _, combat, headers, _, ward = shield_battle
    await set_slots(db_session, ward, 'explicit')
    combat_server_dice(d20=[10], damage=[3])
    url, _, waiting = await start(client, shield_battle)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    await db_session.refresh(ward)
    ward.spell_slots = {'1st': 3, '4th': 0}
    await db_session.commit()
    body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': prompt['pending_reaction_id'], 'spell_slot_level': 4}
    refused = await client.post(url + '/reaction', headers=headers, json=body)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.spell_slots == {'1st': 3, '4th': 0} and 'shield_spell' not in ward.conditions
    assert not combat.turn_states[ward.id].get('reaction_used')
    current = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert [o['spell_slot_level'] for o in current['options']] == [1]
    done = await client.post(url + '/reaction', headers=headers, json={**body, 'spell_slot_level': 1})
    assert done.status_code == 200, done.text
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 2, '4th': 0}


@pytest.mark.parametrize('after_commit', [False, True])
async def test_selected_slot_survives_commit_failure_and_retry(client, db_session, shield_battle,
        combat_server_dice, monkeypatch, after_commit):
    from services import combat_spell_hit_reaction_service, state_revision_service
    _, _, combat, headers, _, ward = shield_battle
    await set_slots(db_session, ward, 'explicit')
    combat_server_dice(d20=[10], damage=[3])
    url, _, waiting = await start(client, shield_battle)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': prompt['pending_reaction_id'], 'spell_slot_level': 4}
    commit = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('shield slot commit fault')
    monkeypatch.setattr(combat_spell_hit_reaction_service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='shield slot commit fault'):
        await client.post(url + '/reaction', headers=headers, json=body)
    monkeypatch.setattr(combat_spell_hit_reaction_service, 'commit_revisioned', commit)
    done = await client.post(url + '/reaction', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['reaction_effect']['slot_level'] == 4, done.text
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 3, '4th': 0}


async def test_guest_slot_choice_stays_private_and_follows_current_control(client, db_session,
        shield_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    await set_slots(db_session, ward, 'explicit')
    guest = User(id=str(uuid4()), username='shield-slots-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    url, _, waiting = await start(client, shield_battle)
    assert waiting.get('reaction_prompt') is None
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('pending_attack_reaction' not in str(data) for uid, data in events if uid == caster.user_id)
    assert any('spell_slot_level' in str(data) for uid, data in events if uid == guest.id)
    own = (await client.get(url, headers=guest_headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert [o['spell_slot_level'] for o in own['options']] == [1, 4]
    body = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'shield',
        'pending_reaction_id': own['pending_reaction_id'], 'spell_slot_level': 4}
    assert (await client.post(url + '/reaction', headers=host, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=body)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=body)
    assert done.status_code == 200 and done.json()['reaction_effect']['slot_level'] == 4, done.text
