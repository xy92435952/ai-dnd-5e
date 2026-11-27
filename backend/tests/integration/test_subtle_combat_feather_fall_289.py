"""Native mapped drops keep Subtle Feather Fall material and counterspell timing."""
import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_combat_feather_fall_169 import authored_combat_drop, upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_counter_170 import (
    add_reactors, begin_fall, check_terminal, confirm, restored, snapshot,
)
from tests.integration.test_long_casting_counterspell import choice as counter_choice


pytestmark = pytest.mark.integration


def configure_sorcerer(actor, *, silent):
    actor.char_class, actor.subclass, actor.level = 'Sorcerer', 'Draconic Bloodline', 7
    actor.class_resources = {'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 7}
    actor.conditions = ['silenced'] if silent else []


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_silenced_feather_fall_keeps_visible_material_and_original_fall(
        client, db_session, authored_combat_drop, answer):
    session, actor, combat, headers, _, rolls = authored_combat_drop
    configure_sorcerer(actor, silent=True)
    await db_session.commit()
    observer, enemy_id = await add_reactors(db_session, session, actor, combat, offer_party_choice=True)
    url = f'/game/combat/{session.id}'
    move, fall = await begin_fall(client, url, headers, actor, combat, answer)
    active = await restored(client, url, headers, answer + '-feather-fall')
    fall_prompt = active['turn_states'][actor.id]['pending_attack_reaction']
    assert [(row.get('metamagic'), row['target_ids'], row['slot_level_number'])
        for row in fall_prompt['options']] == [('subtle', [actor.id], 1)]
    assert '1术法点' in fall_prompt['options'][0]['cost']
    assert '材料' in fall_prompt['options'][0]['effect']

    invalid = await client.post(url + '/reaction', headers=headers, json=fall)
    assert invalid.status_code == 409, invalid.text
    await db_session.refresh(actor)
    assert actor.spell_slots == {'1st': 2} and actor.class_resources['sorcery_points'] == 7

    cast = {**fall, 'metamagic': 'subtle'}
    paid = await confirm(client, url, headers, '/reaction', cast, answer + '-paid')
    assert paid.get('pending_counterspell'), paid
    await snapshot(db_session, session, actor, combat, observer)
    assert actor.hp_current == 30 and actor.spell_slots == {'1st': 1}
    assert actor.class_resources['sorcery_points'] == 6
    assert actor.equipment == {'gear': ['Small Feather']}
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20}
    assert combat.turn_states[actor.id]['movement_used'] == 1
    assert combat.turn_states[actor.id]['reaction_used'] and combat.turn_states[enemy_id]['reaction_used']
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert rolls == [(20, 18), (20, 1)]
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert window.stack[0].metamagic is None
    assert window.cast_state['payment']['metamagic'] == 'subtle'
    assert window.cast_state['payment']['sorcery_points_paid'] == 1

    assert await confirm(client, url, headers, '/reaction', cast, answer + '-replay') == paid
    wrong_mode = await client.post(url + '/reaction', headers=headers, json=fall)
    assert wrong_mode.status_code == 409, wrong_mode.text
    await db_session.refresh(actor)
    actor.equipment = {}
    await db_session.commit()
    reaction = counter_choice(observer, combat, paid['reaction_prompt'], answer,
        **({'spell_slot_level': 3} if answer == 'counterspell' else {}))
    done = await confirm(client, url, headers, '/reaction', reaction, answer + '-resolve')
    assert not done.get('pending_movement') and not done.get('pending_counterspell'), done
    await snapshot(db_session, session, actor, combat, observer)
    saved = await confirm(client, url, headers, '/reaction', cast, answer + '-saved')
    assert saved['reaction_effect']['metamagic'] == 'subtle'
    assert saved['reaction_effect']['sorcery_points_paid'] == 1
    protected = answer == 'counterspell'
    assert actor.hp_current == (30 if protected else 23)
    assert actor.spell_slots == {'1st': 1} and actor.class_resources['sorcery_points'] == 6
    assert combat.entity_positions[actor.id] == {'x': 2, 'y': 1, 'z': 20 if protected else 0}
    assert ('prone' in actor.conditions) is (not protected)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    await check_terminal(client, url, headers, db_session, session, actor, combat, observer,
        [('/move', move), ('/reaction', cast), ('/reaction', reaction)], answer)
    assert rolls == [(20, 18), (20, 1)] + ([] if protected else [(6, 3), (6, 4)])


async def test_live_feather_fall_rebuild_recovers_both_modes_only_with_material(
        client, db_session, authored_combat_drop):
    session, actor, combat, headers, _, rolls = authored_combat_drop
    configure_sorcerer(actor, silent=False)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    _, fall = await begin_fall(client, url, headers, actor, combat, 'modes')
    state = await restored(client, url, headers, 'modes-both')
    pending = state['turn_states'][actor.id]['pending_attack_reaction']
    assert [(row.get('metamagic'), row['slot_level_number']) for row in pending['options']] == [(None, 1), ('subtle', 1)]

    await db_session.refresh(actor)
    actor.equipment = {}
    await db_session.commit()
    state = await restored(client, url, headers, 'modes-no-material')
    renewed = state['turn_states'][actor.id]['pending_attack_reaction']
    assert renewed['pending_reaction_id'] == pending['pending_reaction_id']
    assert renewed['options'] == [] and renewed['can_react']
    invalid = await client.post(url + '/reaction', headers=headers, json={**fall, 'metamagic': 'subtle'})
    assert invalid.status_code == 409, invalid.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.spell_slots == {'1st': 2} and actor.class_resources['sorcery_points'] == 7
    assert not combat.turn_states[actor.id].get('reaction_used')
    assert actor.hp_current == 30 and combat.entity_positions[actor.id]['z'] == 20
    assert rolls == [(20, 18), (20, 1)]

    result = await confirm(client, url, headers, '/reaction', {**fall, 'reaction_type': 'decline'}, 'modes-decline')
    assert not result.get('pending_movement') and rolls == [(20, 18), (20, 1), (6, 3), (6, 4)]
