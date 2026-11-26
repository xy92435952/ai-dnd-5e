"""A second push can offer Feather Fall underneath a paid first push."""
import pytest

from services.combat_movement_frame_service import movement_frame
from tests.integration.test_pushing_indomitable_hazards import (  # noqa: F401
    battle, prepare_hit, pushing_battle, trip_battle,
)
from tests.integration.test_reaction_pushing import select
from tests.integration.test_ready_postroll_precision import postroll_sentry
from tests.integration.test_ready_trigger_choice import choice

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('protect', [True, False], ids=['protect', 'decline'])
async def test_nested_ready_push_fall_restores_original_damage_receipt(
        client, db_session, pushing_battle, combat_server_dice, protect):
    session, combat, hero, ward, headers, url, _ = pushing_battle
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
    combat.entity_positions = {identity: {**point, 'z': 20} for identity, point in combat.entity_positions.items()}
    combat.grid_data = {'6_8': {'terrain': 'drop', 'label': 'Ledge'},
        '_authored_fall_cells': {'6_8': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'Ledge'}}}
    await db_session.commit()
    original = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, ward):
        await db_session.refresh(entity)
    ward.char_class, ward.subclass = 'Wizard', None
    ward.class_resources = {}
    ward.known_spells = ward.prepared_spells = ['Feather Fall']
    ward.spell_slots = {'1st': 2}
    ward.equipment = {'gear': ['Small Feather']}
    await db_session.commit()
    first = await client.post(url + '/damage-roll', headers=headers, json=original)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    ready = first.json()['reaction_prompt']
    assert ready['trigger'] == 'readied_attack' and ready['reactor_character_id'] == actor.id
    released = choice(actor, combat, ready, 'ready_attack')
    combat_server_dice(d20=[17], damage=[3])
    second = await client.post(url + '/reaction', headers=headers, json=released)
    assert second.status_code == 200 and second.json()['pending_movement'], second.text
    original_hit = second.json()['reaction_prompt']
    assert original_hit['maneuver_stage'] == 'hit'
    chosen = select(actor, combat, original_hit)
    combat_server_dice(d20=[1], damage=[5])
    pushed = await client.post(url + '/reaction', headers=headers, json=chosen)
    assert pushed.status_code == 200 and pushed.json()['pending_movement'], pushed.text
    fall = pushed.json()['reaction_prompt']
    assert fall['trigger'] == 'fall_damage' and fall['reactor_character_id'] == ward.id
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 8, 'z': 20}
    outer = movement_frame(combat, ward.id, 0)
    child = movement_frame(combat, ward.id, 1)
    assert outer['source']['kind'] == 'pushing' and child['source']['kind'] == 'movement_hit'
    assert [outer['progress']['result']['distance_ft'], child['progress']['result']['distance_ft']] == [5, 5]
    hit_hp = ward.hp_current
    waiting = await client.post(url + '/damage-roll', headers=headers, json=original)
    assert waiting.status_code == 200 and waiting.json()['pending_pushing'], waiting.text
    assert waiting.json()['damage_roll'] == first.json()['damage_roll']
    public = await client.get(url, headers=headers)
    assert public.status_code == 200
    assert public.json()['turn_states'][ward.id]['pending_attack_reaction']['pending_reaction_id'] == fall['pending_reaction_id']
    assert not any(key in public.text for key in ('fall_event', 'fall_wait', 'pending_movement_continuation'))
    reaction = choice(ward, combat, fall, 'feather_fall' if protect else 'decline')
    combat_server_dice(d20=[], damage=[] if protect else [3, 4])
    resolved = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert resolved.status_code == 200 and not resolved.json()['pending_movement'], resolved.text
    final = await client.post(url + '/damage-roll', headers=headers, json=original)
    assert final.status_code == 200 and not final.json()['pending_pushing'], final.text
    assert final.json()['damage_roll'] == first.json()['damage_roll']
    assert final.json()['total_damage'] == first.json()['total_damage']
    effect = final.json()['maneuver_effect']['ready_action_results'][0]['maneuver_effect']
    assert effect['distance_ft'] == 5 and effect['requested_distance_ft'] == 15
    assert effect['save']['success'] is False
    position = {'x': 6, 'y': 8, 'z': 20 if protect else 0}
    assert effect['to'] == position
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == hit_hp - (0 if protect else 7)
    assert ward.spell_slots == {'1st': 1 if protect else 2}
    assert combat.entity_positions[ward.id] == position
    assert combat.turn_states[ward.id]['movement_used'] == 3
    assert combat.turn_states[hero.id]['attacks_made'] == 1 and combat.turn_states[actor.id]['reaction_used']
    assert not movement_frame(combat, ward.id)
    for body in (released, chosen, reaction):
        again = await client.post(url + '/reaction', headers=headers, json=body)
        assert again.status_code == 200 and not again.json()['pending_movement'], again.text
