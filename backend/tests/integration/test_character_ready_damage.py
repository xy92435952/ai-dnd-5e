"""Character readied hits through normal movement, including stored move replay."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_absorb_elements_service import apply_absorb_elements_state
from models import Character
from services.combat_ready_action_service import build_ready_attack_payload
from services.combat_spell_effect_service import _apply_condition_to_character
from tests.integration.test_ready_incoming_reactions import incoming_battle, prepare_ready  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('effect', ["Hunter's Mark", 'Hex', 'Absorb Elements'])
@pytest.mark.parametrize('critical', [False, True])
async def test_character_ready_hit_defends_typed_damage_and_move_replay_preserves_resources(
    client, db_session, incoming_battle, combat_server_dice, effect, critical,
):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    hero.conditions = []
    hero.derived = {**hero.derived, 'resistances': ['piercing'], 'immunities': ['cold'], 'vulnerabilities': ['necrotic']}
    # This suite covers automatic settlement when no defensive resource remains.
    hero.class_resources = {**hero.class_resources, 'temporary_hp': 2, 'superiority_dice_remaining': 0}
    attacker = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Readied ally',
        char_class='Fighter', race='Human', level=10, hp_current=30, ability_scores=deepcopy(hero.ability_scores),
        derived={'hp_max': 30, 'ac': 15}, is_player=False, conditions=[], condition_durations={},
        equipment={'weapons': [{'name': 'Javelin', 'equipped': True}]},
        concentration=effect if effect != 'Absorb Elements' else None,
        class_resources={})
    if effect == 'Absorb Elements': apply_absorb_elements_state(attacker, 'cold', 1, combat=combat)
    else:
        _apply_condition_to_character(hero, 'hunters_marked' if effect == "Hunter's Mark" else 'hexed', 600,
            caster_id=attacker.id, spell_name=effect, is_concentration=True, spell_level=1)
    db_session.add(attacker)
    session.game_state = {**session.game_state, 'companion_ids': [attacker.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': attacker.id, 'name': attacker.name, 'is_enemy': False}]
    combat.entity_positions = {**combat.entity_positions, attacker.id: {'x': 5, 'y': 4}}
    combat.turn_states = {**combat.turn_states, 'enemy': {}, attacker.id: {
        'action_used': True, 'attacks_made': 2, 'attacks_max': 2, 'attacks_previous_actions': 2,
        'ready_action': build_ready_attack_payload(actor_id=attacker.id, actor_name=attacker.name,
            target_id=hero.id, target_name=hero.name, trigger_match='enters_reach')}}
    await db_session.commit()
    combat_server_dice(d20=[20 if critical else 19], damage=[3])
    url = f'/game/combat/{session.id}/move'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    result = first.json()['ready_action_results'][0]
    assert result['actor_id'] == attacker.id and result['attack_result']['is_crit'] is critical
    components = result['damage_components']
    assert result['raw_damage'] == sum(part['damage'] for part in components)
    assert len(components) == (1 if effect == 'Absorb Elements' else 2)
    # Mark shares piercing, Hex remains vulnerable necrotic; Absorb cannot trigger off-turn.
    physical = sum(part['damage'] for part in components if part['damage_type'] == 'piercing')
    necrotic = sum(part['damage'] for part in components if part['damage_type'] == 'necrotic')
    expected = physical // 2 + necrotic * 2
    assert result['damage'] == expected
    if effect != 'Absorb Elements': assert components[1]['damage'] == (6 if critical else 3)
    await db_session.refresh(hero)
    await db_session.refresh(attacker)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 - max(0, expected - 2)
    assert hero.class_resources.get('temporary_hp', 0) == max(0, 2 - expected)
    assert ('absorb_elements' in attacker.class_resources) == (effect == 'Absorb Elements')
    assert combat.turn_states[attacker.id]['reaction_used']
    assert combat.turn_states[attacker.id]['attacks_made'] == 2
    assert combat.turn_states[attacker.id]['attacks_previous_actions'] == 2
    saved = deepcopy((hero.hp_current, hero.class_resources, attacker.class_resources, combat.turn_states))
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(hero)
    await db_session.refresh(attacker)
    await db_session.refresh(combat)
    assert (hero.hp_current, hero.class_resources, attacker.class_resources, combat.turn_states) == saved
