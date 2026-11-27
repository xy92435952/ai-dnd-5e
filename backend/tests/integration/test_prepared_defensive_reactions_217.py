"""Prepared and known caster access to Absorb Elements through native commands."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import initialize_gameplay
from services.spell_reference_service import PREPARED_SPELLS_CONFIRMED
from services.spell_service import spell_service
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request as native_request
from tests.integration.test_spell_hit_shield import choice, shield_battle  # noqa: F401
from tests.integration.test_spell_preparation_timing import prepare
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
ORIGINAL_SLOTS = {'1st': 2, '3rd': 1}
ORIGINAL_ROLLS = [(20, 10), (10, 3), (10, 3)]
CURE_WOUNDS = next(spell['name'] for spell in spell_service.get_for_class('Druid') if spell['name_en'] == 'Cure Wounds')


async def configure(db, client, battle, label, *, caster_class, subclass=None, prepared=None):
    session, caster, combat, headers, _, ward = battle
    ward.char_class, ward.subclass = caster_class, subclass
    ward.level = 7 if caster_class == 'Fighter' else 5
    ward.ability_scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 16, 'cha': 16}
    ward.derived = {**calc_derived(caster_class, ward.level, ward.ability_scores, subclass), 'hp_max': 100, 'ac': 15}
    ward.known_spells = ['Absorb Elements'] + ([CURE_WOUNDS] if caster_class == 'Druid' else [])
    ward.prepared_spells, ward.conditions, ward.condition_durations = [], [], {}
    ward.class_resources, ward.equipment, ward.spell_slots = {}, {}, dict(ORIGINAL_SLOTS)
    ward.hp_current = 100
    session.combat_active = False
    initialize_gameplay(session, [caster, ward])
    set_character_control(session, ward, user_id=session.user_id)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    combat.grid_data = {}
    await db.commit()
    if prepared is not None:
        response, body = await prepare(client, ward, headers, prepared)
        capture(f'{label}-prepare', response.json(), status=response.status_code, request=body)
        assert response.status_code == 200, response.text
        assert response.json()['prepared_spells'] == prepared
        await db.refresh(ward)
        await db.refresh(session)
        assert ward.prepared_spells == prepared
        assert ward.class_resources.get(PREPARED_SPELLS_CONFIRMED) is True
    else:
        assert ward.prepared_spells == [] and PREPARED_SPELLS_CONFIRMED not in ward.class_resources
    assert 'Absorb Elements' in ward.known_spells
    session.combat_active = True
    await db.commit()


async def open_fire(client, db, battle, recorded, label):
    session, _, combat, headers, spell, ward = battle
    dice, rolls = recorded
    dice(d20=[10], damage=[3, 3])
    url = f'/game/combat/{session.id}'
    proposal = await native_request(client, f'{label}-fire-roll', url+'/spell-roll', headers,
        {**spell, 'spell_name': 'Fire Bolt', 'spell_level': 0})
    original = {'pending_spell_id': proposal['pending_spell_id']}
    opening = await native_request(client, f'{label}-fire-confirm', url+'/spell-confirm', headers, original)
    assert opening == await native_request(client, f'{label}-fire-confirm-replay', url+'/spell-confirm', headers, original)
    pending = await ward_prompt(client, url, headers, ward, f'{label}-first-board')
    await db.refresh(ward)
    await db.refresh(combat)
    return url, original, opening, pending, rolls


async def ward_prompt(client, url, headers, ward, label):
    board = await native_request(client, label, url, headers)
    return (board['turn_states'].get(ward.id) or {}).get('pending_attack_reaction') or {}


def absorb_slots(pending):
    return [option['spell_slot_level'] for option in pending.get('options', []) if option['type'] == 'absorb_elements']


async def read_spend(db, ward, combat):
    await db.refresh(ward)
    await db.refresh(combat)
    return {'hp': ward.hp_current, 'slots': deepcopy(ward.spell_slots), 'conditions': deepcopy(ward.conditions),
        'reaction_used': bool(get_turn_state(combat, ward.id).get('reaction_used')),
        'rider': deepcopy(ward.class_resources.get('absorb_elements'))}


@pytest.mark.parametrize(('caster_class', 'subclass', 'prepared', 'allowed'), [
    ('Druid', None, [], False),
    ('Druid', None, [CURE_WOUNDS], False),
    ('Druid', None, ['Absorb Elements'], True),
    ('Druid', None, None, True),
    ('Sorcerer', None, None, True),
    ('Fighter', 'Eldritch Knight', None, True),
], ids=['druid-confirmed-empty', 'druid-prepared-other', 'druid-prepared-absorb',
        'druid-legacy-empty', 'sorcerer-known', 'eldritch-knight-known'])
async def test_fire_bolt_absorb_uses_native_preparation(
        client, db_session, shield_battle, recorded_dice, request,
        caster_class, subclass, prepared, allowed):
    db = db_session
    _, _, combat, headers, _, ward = shield_battle
    label = request.node.callspec.id
    await configure(db, client, shield_battle, label, caster_class=caster_class, subclass=subclass, prepared=prepared)
    url, original, opening, pending, rolls = await open_fire(client, db, shield_battle, recorded_dice, label)
    options = absorb_slots(pending)
    start = await read_spend(db, ward, combat)
    if options:
        assert options == [1, 3]
        assert pending['resolution_stage'] == 'before_damage'
        assert start == {'hp': 100, 'slots': ORIGINAL_SLOTS, 'conditions': [], 'reaction_used': False, 'rider': None}
        command = {**choice(ward, combat, pending, 'absorb_elements'), 'spell_slot_level': 3}
        accepted = await native_request(client, f'{label}-actual-absorb', url+'/reaction', headers, command)
        assert accepted == await native_request(client, f'{label}-same-absorb', url+'/reaction', headers, command)
    done = await native_request(client, f'{label}-terminal-root', url+'/spell-confirm', headers, original)
    assert done == await native_request(client, f'{label}-same-terminal-root', url+'/spell-confirm', headers, original)
    terminal = await read_spend(db, ward, combat)
    capture(f'{label}-facts', {'prepared': ward.prepared_spells, 'offered_slots': options,
        'waiting': bool(opening.get('pending_save')), 'waiting_state': start, 'terminal_state': terminal,
        'damage': done['damage'], 'rolls': rolls})
    assert rolls == ORIGINAL_ROLLS
    assert bool(options) is allowed
    assert bool(opening.get('pending_save')) is allowed and not done.get('pending_save')
    assert terminal['hp'] == (97 if allowed else 94) and done['damage'] == (3 if allowed else 6)
    assert terminal['slots'] == {'1st': 2, '3rd': 0 if allowed else 1}
    assert terminal['reaction_used'] is allowed
    assert ('fire_resistance' in terminal['conditions']) is allowed
    assert bool(terminal['rider']) is allowed
    if allowed:
        assert terminal['rider']['damage_type'] == 'fire' and terminal['rider']['damage_dice'] == '3d6'
        assert terminal['rider']['eligible_turn_token'] is None


async def test_paid_fire_parent_rechecks_removed_preparation_without_replacing_saved_dice(
        client, db_session, shield_battle, recorded_dice):
    db = db_session
    _, _, combat, headers, _, ward = shield_battle
    label = 'druid-preparation-removed'
    await configure(db, client, shield_battle, label, caster_class='Druid', prepared=['Absorb Elements'])
    url, original, opening, pending, rolls = await open_fire(client, db, shield_battle, recorded_dice, label)
    assert opening['pending_save'] and absorb_slots(pending) == [1, 3]
    command = {**choice(ward, combat, pending, 'absorb_elements'), 'spell_slot_level': 3}
    # Setup an authoritative sheet change without granting the player an in-combat preparation command.
    ward.prepared_spells = [CURE_WOUNDS]
    await db.commit()
    before = await read_spend(db, ward, combat)
    projected = await ward_prompt(client, url, headers, ward, f'{label}-refreshed')
    assert projected['pending_reaction_id'] == pending['pending_reaction_id']
    response = await client.post(url+'/reaction', headers=headers, json=command)
    capture(f'{label}-stale-offer-use', response.json(), status=response.status_code, request=command)
    after = await read_spend(db, ward, combat)
    if response.status_code == 409:
        decline = choice(ward, combat, pending, 'decline')
        declined = await native_request(client, f'{label}-decline', url+'/reaction', headers, decline)
        assert declined == await native_request(client, f'{label}-decline-replay', url+'/reaction', headers, decline)
    done = await native_request(client, f'{label}-terminal-root', url+'/spell-confirm', headers, original)
    assert done == await native_request(client, f'{label}-same-terminal-root', url+'/spell-confirm', headers, original)
    terminal = await read_spend(db, ward, combat)
    capture(f'{label}-facts', {'projected_slots': absorb_slots(projected), 'response_status': response.status_code,
        'before': before, 'after_submit': after, 'terminal': terminal, 'rolls': rolls})
    assert absorb_slots(projected) == [] and response.status_code == 409
    assert before == after == {'hp': 100, 'slots': ORIGINAL_SLOTS,
        'conditions': [], 'reaction_used': False, 'rider': None}
    assert done['damage'] == 6 and not done.get('pending_save') and rolls == ORIGINAL_ROLLS
    assert terminal == {**before, 'hp': 94}
