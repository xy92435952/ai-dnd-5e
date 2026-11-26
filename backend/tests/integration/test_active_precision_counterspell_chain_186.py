import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_active_hit_confirmation import attack, hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, incoming_battle, protection_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_spell_hit_shield import choice

pytestmark = pytest.mark.integration


async def test_precision_parent_and_reaction_receipts_follow_counter_window(
    client, db_session, hit_battle, combat_server_dice,
):
    session, _, combat, headers, ward, source, original = hit_battle
    source.subclass = 'Battle Master'
    source.derived = calc_derived('Fighter', 10, source.ability_scores, source.subclass)
    source.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['precision', 'trip']}
    await db_session.commit()
    peer = await arm_counters(db_session, session, combat, ward)
    set_character_control(session, peer, user_id=session.user_id)
    combat.turn_order = [*combat.turn_order[:-2], *reversed(combat.turn_order[-2:])]
    await db_session.commit()

    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[5], damage=[6])
    missed = await attack(client, hit_battle)
    assert not missed['hit'] and missed['pending_maneuver']
    precision = {'character_id': source.id, 'combat_id': combat.id, 'reaction_type': 'precision_attack',
        'target_id': ward.id, 'pending_reaction_id': missed['reaction_prompt']['pending_reaction_id']}
    improved = await client.post(url + '/reaction', headers=headers, json=precision)
    assert improved.status_code == 200 and improved.json()['pending_defense'], improved.text
    hit = improved.json()
    shield = choice(ward, combat, hit['reaction_prompt'])
    pending = await client.post(url + '/reaction', headers=headers, json=shield)
    assert pending.status_code == 200 and pending.json().get('pending_counterspell'), pending.text
    waiting = pending.json()
    reaction = waiting['reaction_prompt']
    assert reaction['reactor_character_id'] == peer.id
    decline = counter_choice(peer, combat, reaction, 'decline')

    async def read_origins():
        checks = [await client.post(url + suffix, headers=headers, json=body)
                  for suffix, body in [('/attack-roll', original), ('/reaction', precision)]]
        assert all(item.status_code == 200 for item in checks), [item.text for item in checks]
        return [item.json() for item in checks]

    paused = await read_origins()
    for receipt in paused:
        assert receipt['pending_counterspell'] and receipt['pending_defense'] and receipt['pending_save']
        assert receipt['d20'] == 5 and receipt['maneuver']['roll'] == 6
    premature = await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': hit['pending_attack_id']})
    assert premature.status_code == 409

    await db_session.refresh(session)
    game = read_gameplay_state(session)
    precision_key = f"reaction:{precision['pending_reaction_id']}"
    saved_fingerprint = game.adjudication.combat_commands[precision_key].fingerprint
    game.adjudication.combat_commands[precision_key].fingerprint = 'f' * 64
    write_gameplay_state(session, game)
    await db_session.commit()
    revision = session.combat_revision
    refused = await client.post(url + '/reaction', headers=headers, json=decline)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(session)
    assert session.combat_revision == revision
    game = read_gameplay_state(session)
    game.adjudication.combat_commands[precision_key].fingerprint = saved_fingerprint
    write_gameplay_state(session, game)
    await db_session.commit()

    ended = await client.post(url + '/reaction', headers=headers, json=decline)
    assert ended.status_code == 200, ended.text
    result = ended.json()
    assert result['attack_roll_resumed'] and result['reaction_effect']['counterspelled']
    assert not result['pending_counterspell'] and not result['reaction_effect']['hit_blocked']
    final = await read_origins()
    for receipt in final:
        assert receipt['hit'] and receipt['d20'] == 5 and receipt['maneuver']['roll'] == 6
        assert not receipt['pending_counterspell'] and not receipt['pending_defense']
    assert await read_origins() == final
    await db_session.refresh(source)
    await db_session.refresh(ward)
    assert source.class_resources['superiority_dice_remaining'] == 3
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 2} and 'shield_spell' not in ward.conditions
