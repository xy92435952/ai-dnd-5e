"""A Wizard's known but unprepared Absorb Elements cannot react to Fire Bolt."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import initialize_gameplay
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_spell_hit_shield import choice, shield_battle  # noqa: F401
from tests.integration.test_spell_preparation_timing import prepare
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', (
    'confirmed-empty', 'confirmed-other', 'prepared', 'known-eldritch-knight', 'legacy-empty',
))
async def test_native_fire_bolt_absorb_elements_respects_current_preparation(
        client, db_session, shield_battle, recorded_dice, mode):
    session, caster, combat, headers, spell, ward = shield_battle
    label = f'absorb-prepare-{mode}'
    wizard = mode != 'known-eldritch-knight'
    chosen = {
        'confirmed-empty': [],
        'confirmed-other': ['Magic Missile'],
        'prepared': ['Absorb Elements'],
    }.get(mode)
    allowed = mode in {'prepared', 'known-eldritch-knight', 'legacy-empty'}
    ward.char_class, ward.subclass, ward.level = ('Wizard', None, 5) if wizard else ('Fighter', 'Eldritch Knight', 7)
    ward.ability_scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    ward.derived = {**calc_derived(ward.char_class, ward.level, ward.ability_scores, ward.subclass),
        'hp_max': 100, 'ac': 15}
    ward.known_spells, ward.prepared_spells = ['Absorb Elements', 'Magic Missile'], []
    ward.class_resources, ward.equipment, ward.spell_slots = {}, {}, {'1st': 2}
    ward.conditions, ward.condition_durations, ward.hp_current = [], {}, 100
    session.combat_active = False
    initialize_gameplay(session, [caster, ward])
    set_character_control(session, ward, user_id=session.user_id)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    if chosen is not None:
        prepared, body = await prepare(client, ward, headers, chosen)
        capture(f'{label}-actual-prepare', prepared.json(), status=prepared.status_code, request=body)
        assert prepared.status_code == 200, prepared.text
        assert prepared.json()['prepared_spells'] == chosen
        await db_session.refresh(ward)
        await db_session.refresh(session)
        assert ward.prepared_spells == chosen and ward.class_resources.get(PREPARED_SPELLS_CONFIRMED) is True
    else:
        assert ward.prepared_spells == [] and PREPARED_SPELLS_CONFIRMED not in ward.class_resources
    assert 'Absorb Elements' in ward.known_spells
    assert not ward.conditions and ward.hp_current == 100 and ward.spell_slots == {'1st': 2}
    session.combat_active = True
    await db_session.commit()

    set_dice, rolls = recorded_dice
    set_dice(d20=[10], damage=[3, 3])
    url = f'/game/combat/{session.id}'
    attack = {**spell, 'spell_name': 'Fire Bolt', 'spell_level': 0}
    proposal = await request(client, f'{label}-fire-roll', url+'/spell-roll', headers, attack)
    original = {'pending_spell_id': proposal['pending_spell_id']}
    opening = await request(client, f'{label}-fire-confirm', url+'/spell-confirm', headers, original)
    snapshot = await request(client, f'{label}-lookup', url, headers)
    prompt = (snapshot['turn_states'].get(ward.id) or {}).get('pending_attack_reaction') or {}
    absorb = [option for option in prompt.get('options', []) if option['type'] == 'absorb_elements']
    await db_session.refresh(ward)
    opening_hp = ward.hp_current
    outcome = terminal = None
    if absorb:
        assert [option['spell_slot_level'] for option in absorb] == [1]
        assert prompt['resolution_stage'] == 'before_damage'
        assert opening_hp == 100
        assert await request(client, f'{label}-same-fire-wait', url+'/spell-confirm', headers, original) == opening
        answer = {**choice(ward, combat, prompt, 'absorb_elements'), 'spell_slot_level': 1}
        outcome = await request(client, f'{label}-actual-absorb', url+'/reaction', headers, answer)
        assert await request(client, f'{label}-same-absorb', url+'/reaction', headers, answer) == outcome
    terminal = await request(client, f'{label}-terminal-fire', url+'/spell-confirm', headers, original)
    assert await request(client, f'{label}-same-terminal-fire', url+'/spell-confirm', headers, original) == terminal
    for row in (session, combat, ward):
        await db_session.refresh(row)
    state = {'prepared_spells': deepcopy(ward.prepared_spells), 'known_spells': ward.known_spells,
        'prepared_confirmed': ward.class_resources.get(PREPARED_SPELLS_CONFIRMED) is True,
        'class': ward.char_class, 'subclass': ward.subclass, 'opening_hp': opening_hp,
        'offered_absorb': bool(absorb), 'paid_absorb': outcome is not None,
        'opening_pending_save': bool(opening.get('pending_save')), 'hp': ward.hp_current,
        'slots': deepcopy(ward.spell_slots), 'reaction_used': bool(get_turn_state(combat, ward.id).get('reaction_used')),
        'rider': (ward.class_resources or {}).get('absorb_elements'), 'conditions': ward.conditions,
        'terminal_damage': terminal['damage'], 'dice': rolls.copy()}
    capture(f'{label}-native-observed', state)
    assert rolls == [(20, 10), (10, 3), (10, 3)]
    assert bool(absorb) is allowed, state
    assert ward.hp_current == (97 if allowed else 94) and terminal['damage'] == (3 if allowed else 6)
    assert ward.spell_slots == {'1st': 1 if allowed else 2}
    assert state['reaction_used'] is allowed
    assert ('fire_resistance' in ward.conditions) is allowed
    assert bool(state['rider']) is allowed
    if allowed:
        assert state['rider']['damage_dice'] == '1d6' and state['rider']['damage_type'] == 'fire'
