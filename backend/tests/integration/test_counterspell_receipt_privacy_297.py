from datetime import datetime
from uuid import uuid4

import pytest

from tests.integration.test_defense_counterspell import defense_battle, incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_guest_counterspell_receipts_hide_defenders_concentration_choice(
    client, db_session, defense_battle, sample_user, combat_server_dice
):
    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    from services.combat_death_save_service import turn_token
    from tests.integration.test_long_casting_counterspell import choice

    session, defender, combat, host_headers, _, observer = defense_battle
    guest = User(id=str(uuid4()), username='audit-counterspell-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer = True
    session.host_user_id = sample_user.id
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=defender.id,
                      role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=observer.id,
                      role='player', last_seen_at=datetime.utcnow()),
    ])
    set_character_control(session, observer, user_id=guest.id)
    defender.char_class, defender.subclass, defender.level = 'Fighter', 'Champion', 9
    defender.concentration = 'Bless'
    defender.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Druid',
                      'cantrips': ['Guidance', 'Produce Flame'], 'spell': 'Absorb Elements'}]
    defender.class_resources = {'magic_initiate_spell_uses_remaining': 1, 'indomitable_remaining': 1}
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[12, 1], damage=[6])
    url = f'/game/combat/{session.id}'

    async def get_board(headers):
        response = await client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    async def post(path, headers, body):
        response = await client.post(url + path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    opening = await post('/ai-turn', host_headers, {
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
    })
    hit = opening['reaction_prompt']
    assert hit['resolution_stage'] == 'before_damage'
    paid = await post('/reaction', host_headers, {
        'character_id': defender.id, 'combat_id': combat.id, 'target_id': 'enemy',
        'reaction_type': 'absorb_elements', 'absorb_elements_source': 'magic_initiate',
        'pending_reaction_id': hit['pending_reaction_id'],
    })
    assert paid['pending_counterspell']
    counter = (await get_board(guest_headers))['turn_states'][observer.id]['pending_spell_reaction']
    response_body = choice(observer, combat, counter, 'decline')
    fresh = await post('/reaction', guest_headers, response_body)

    owner_board = await get_board(host_headers)
    private_prompt = owner_board['turn_states'][defender.id]['pending_indomitable']
    assert private_prompt['options'][0]['type'] == 'indomitable'
    private_event = private_prompt['pending_reaction_id']
    guest_board = await get_board(guest_headers)
    replay = await post('/reaction', guest_headers, response_body)

    assert fresh.get('reaction_prompt') is None and replay.get('reaction_prompt') is None
    assert guest_board['reaction_pending']
    assert 'pending_indomitable' not in guest_board['turn_states'][defender.id]
    assert private_event not in str(guest_board)
    leaked = [name for name, receipt in [('fresh', fresh), ('exact_replay', replay)]
              if private_event in str(receipt)
              or (receipt.get('caster_turn_state') or {}).get('pending_indomitable')]
    assert not leaked, f'Counterspell receipt exposes the defender-only choice in {leaked}'
    assert not any('_caster_turn_state_owner_id' in str(receipt) or '_turn_state_owner_id' in str(receipt)
                   for receipt in (fresh, replay))
    assert fresh['pending_save'] and replay['pending_save']
    assert fresh['caster_turn_state']['reaction_used']
    raw = await client.post(url + '/reaction', headers=guest_headers, json={
        'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': private_event,
    })
    assert raw.status_code == 403
    combat_server_dice(d20=[16])
    owner_choice = await post('/reaction', host_headers, {
        'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': private_event,
    })
    assert owner_choice['target_state']['concentration'] == 'Bless'
    await db_session.refresh(defender)
    assert defender.hp_current == 24
    assert defender.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert defender.class_resources['indomitable_remaining'] == 0
