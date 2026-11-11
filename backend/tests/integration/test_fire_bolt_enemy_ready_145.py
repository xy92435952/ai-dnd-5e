"""An unsupported saved enemy object target must never become the mover."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
from services.combat_single_spell_service import bind_fire_bolt_damage
from services.combat_spell_resolution_service import build_spell_resolution_context
from services.gameplay_domain import read_gameplay_state
from services.spell_service import spell_service
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_fire_bolt_objects_145 import OBJECT, object_battle
from tests.integration.test_fire_bolt_145 import NAME, refresh, spy_dice

pytestmark = pytest.mark.integration


async def test_saved_enemy_object_ready_rejects_without_retargeting_or_spending(client,
        db_session, shield_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, mover = shield_battle
    await object_battle(db_session, shield_battle)
    mover.known_spells = []
    set_character_control(session, mover, user_id=caster.user_id)
    ready = build_ready_spell_payload(actor_id='target', actor_name='Fire mage',
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=0,
        trigger_match='any_movement', slot_already_consumed=True, slot_key=None, slots_remaining=None)
    ready.update(single_spell_policy=1, character_level=5,
        spell_target_id=OBJECT, spell_target_name='木箱')
    derived = {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15}
    ready['single_cast_snapshot'] = {'spell': bind_fire_bolt_damage(spell_service.get(NAME), 5),
        'derived': deepcopy(derived), 'spell_context': build_spell_resolution_context(derived)}
    session.game_state = {**session.game_state, 'enemies': [{
        'id': 'target', 'name': 'Fire mage', 'hp_current': 100, 'level': 5,
        'cantrips': [NAME], 'spell_slots': {'1st': 2}, 'derived': derived, 'conditions': [],
        'concentration': build_ready_spell_concentration_name(NAME)}]}
    combat.current_turn_index = 1
    combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 4, 'y': 8},
        mover.id: {'x': 8, 'y': 4}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    original = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, mover.hp_current, mover.spell_slots))
    url = f'/game/combat/{session.id}'
    command = {'entity_id': mover.id, 'to_x': 7, 'to_y': 4, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    for _ in range(2):
        rejected = await client.post(url+'/move', headers=headers, json=command)
        assert rejected.status_code == 409, rejected.text
        await refresh(db_session, session, combat, caster, mover)
        assert original == (session.game_state, session.combat_revision, combat.turn_states,
            combat.entity_positions, caster.spell_slots, mover.hp_current, mover.spell_slots)
        assert combat.turn_states['target']['ready_action']['spell_target_id'] == OBJECT
        assert not combat.turn_states['target'].get('reaction_used')
        profile = read_gameplay_state(session).world.entities[OBJECT].object_combat
        assert profile.hp_current == 30 and not profile.burning
        assert mover.hp_current == 100 and rolls.call_count == 0
