"""An authored enemy reacts to actual player cantrip damage before any HP is lost."""
import json
import os
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.combat.schemas import SpellConfirmRequest, SpellRollRequest
from models import CombatState, Module, Session
from services.combat_death_save_service import turn_token
from services.combat_reaction_component_service import reaction_component_error
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_counterspell_check_210 import origin
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401
from tests.integration.test_world_banishment_absorb_164 import saved_state


pytestmark = pytest.mark.integration
MONSTER_ID = 'elemental-archive-warden'
ABSORB_ELEMENTS = 'Absorb Elements'
CASES = [
    'prepared-lowest-slot',
    'prepared-upcast',
    'known-only-sorcerer',
    'empty-wizard-preparation',
    'occupied-hands',
    'exhausted',
    'necrotic',
]


def authored_package(case):
    slots = {'1st': 1, '3rd': 1}
    if case == 'prepared-upcast':
        slots['1st'] = 0
    if case == 'exhausted':
        slots = {'1st': 0, '3rd': 0}

    monster = {
        'id': MONSTER_ID,
        'name': 'Elemental archive warden',
        'char_class': 'Sorcerer' if case == 'known-only-sorcerer' else 'Wizard',
        'hp': 100,
        'ac': 10,
        'ability_scores': dict(str=10, dex=10, con=10, int=16, wis=10, cha=16),
        'known_spells': [ABSORB_ELEMENTS],
        'spell_slots': slots,
    }
    if case != 'known-only-sorcerer':
        monster['prepared_spells'] = [] if case == 'empty-wizard-preparation' else [ABSORB_ELEMENTS]
    if case == 'occupied-hands':
        monster['equipment'] = {
            'weapons': [{'name': 'Dagger', 'equipped': True}],
            'shield': {'name': 'Shield', 'equipped': True},
        }

    return monster, {
        'format': 'ai-dnd-5e.module',
        'schema_version': 1,
        'ruleset_id': 'dnd5e-2014',
        'name': 'The elemental archive',
        'content': {
            'setting': 'An open archive guarded by an authored spellcaster.',
            'plot_summary': 'The warden bars the party at the doorway.',
            'scenes': [{
                'id': 'elemental-archive',
                'name': 'Open archive',
                'description': 'The two positions are ten feet apart with no walls between them.',
                'order': 0,
                'combat_start': {
                    'party': [{'x': 5, 'y': 5, 'z': 0}],
                    'enemies': {MONSTER_ID: [{'x': 7, 'y': 5, 'z': 0}]},
                },
            }],
            'monsters': [monster],
        },
    }


@pytest.mark.parametrize('case', CASES)
async def test_authored_enemy_absorbs_before_player_cantrip_damage(
        client, db_session, sample_user, sample_character, upload_env, recorded_dice, monkeypatch, case):
    if directory := os.environ.get('C218_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    spell = 'Chill Touch' if case == 'necrotic' else 'Fire Bolt'
    caster = sample_character
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    caster.ability_scores, caster.derived = scores, calc_derived('Wizard', 5, scores)
    caster.hp_current = 30
    caster.cantrips = [spell]
    caster.known_spells, caster.prepared_spells = [], []
    caster.spell_slots = {'1st': 2, '3rd': 1}
    caster.equipment, caster.class_resources, caster.conditions = {}, {}, []
    await db_session.commit()

    authored_monster, package = authored_package(case)
    imported = await upload(client, sample_user, json.dumps(package).encode())
    assert imported.status_code == 200 and imported.json()['status'] == 'done', imported.text
    upload_env[1].assert_not_called()
    module = await db_session.get(Module, imported.json()['id'])
    assert module.parsed_content['authored_schema_version'] == 1
    saved_monster, = module.parsed_content['monsters']
    for field in ('char_class', 'known_spells', 'prepared_spells', 'spell_slots', 'equipment'):
        assert saved_monster.get(field) == authored_monster.get(field)
    capture(f'{case}-author-upload', saved_monster, status=imported.status_code, request=package)

    headers = auth(sample_user)
    session_body = {'module_id': module.id, 'player_character_id': caster.id, 'companion_ids': []}
    created = await request(client, f'{case}-session', '/game/sessions', headers, session_body)
    session = await db_session.get(Session, created['session_id'])
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration',
        'narrative': 'The warden bars the doorway.',
        'needs_check': {'required': False},
        'player_choices': [],
        'state_delta': {
            'combat_trigger': True,
            'initial_enemies': [{'monster_id': MONSTER_ID}],
            'time_cost_minutes': 0,
        },
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    rng, rolls = recorded_dice
    rng(d20=[18, 1, 10], damage=[3, 3])
    entry = {'session_id': session.id, 'character_id': caster.id, 'action_text': 'Approach the archive.',
             'idempotency_key': str(uuid4())}
    started = await request(client, f'{case}-entry', '/game/action', headers, entry)
    assert started['combat_triggered']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id
    enemy, = session.game_state['enemies']
    enemy_id = enemy['id']
    initial_slots = authored_monster['spell_slots']
    assert enemy['source_monster_id'] == MONSTER_ID and enemy['char_class'] == authored_monster['char_class']
    assert enemy['known_spells'] == [ABSORB_ELEMENTS]
    assert enemy['prepared_spells'] == authored_monster.get('prepared_spells', [])
    assert enemy['spell_slots'] == initial_slots and enemy['hp_current'] == 100
    assert combat.entity_positions[caster.id]['x'] == 5 and combat.entity_positions[enemy_id]['x'] == 7
    assert bool(reaction_component_error(enemy, 'absorb_elements')) is (case == 'occupied-hands')
    assert not get_turn_state(combat, enemy_id)['reaction_used']
    initiative = [(20, 18), (20, 1)]
    assert rolls == initiative

    url = f'/game/combat/{session.id}'
    proposal = {'caster_id': caster.id, 'target_ids': [enemy_id], 'spell_name': spell, 'spell_level': 0,
                'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    opening = await request(client, f'{case}-spell-roll', url + '/spell-roll', headers, proposal)
    await db_session.refresh(combat)
    early = await saved_state(db_session, session, caster)
    assert not get_turn_state(combat, caster.id)['action_used'] and rolls == initiative
    assert early[0]['enemies'][0]['hp_current'] == 100 and early[0]['enemies'][0]['spell_slots'] == initial_slots
    proposal_payload = SpellRollRequest(**proposal).model_dump(exclude={
        'd20_value', 'second_d20_value', 'ray_targeting', 'spell_damage_type',
        'area_include_origin', 'area_face_offset_ft',
    })
    proposal_fp = origin(session, combat, f"spell-roll:{proposal['request_id']}", caster.id, proposal_payload)
    assert await request(client, f'{case}-early-exact-proposal', url + '/spell-roll', headers, proposal) == opening
    await request(client, f'{case}-changed-proposal', url + '/spell-roll', headers,
                  {**proposal, 'target_ids': [str(uuid4())]}, status=409)
    assert await saved_state(db_session, session, caster) == early and rolls == initiative

    confirm = {'pending_spell_id': opening['pending_spell_id']}
    completed = await request(client, f'{case}-spell-confirm', url + '/spell-confirm', headers, confirm)
    settled = await saved_state(db_session, session, caster)
    await db_session.refresh(combat)
    settled_enemy, = settled[0]['enemies']
    assert not completed.get('pending_counterspell') and not completed.get('pending_save')
    attack = completed['dice_result']['attack']
    assert attack['d20'] == 10 and attack['attack_total'] == 16 and attack['target_ac'] == 10 and attack['hit']
    assert get_turn_state(combat, caster.id)['action_used']
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    die = 8 if case == 'necrotic' else 10
    expected_rolls = [*initiative, (20, 10), (die, 3), (die, 3)]
    assert rolls == expected_rolls
    confirm_fp = origin(session, combat, f"spell-confirm:{confirm['pending_spell_id']}", caster.id,
                        SpellConfirmRequest(**confirm).model_dump(exclude={
                            'damage_values', 'bardic_inspiration_roll',
                        }))
    for index in (1, 2):
        replay = await request(client, f'{case}-exact-confirm-{index}', url + '/spell-confirm', headers, confirm)
        assert replay == completed
    assert await request(client, f'{case}-late-exact-proposal', url + '/spell-roll', headers, proposal) == opening
    assert await saved_state(db_session, session, caster) == settled and rolls == expected_rolls

    enemy_turn = deepcopy(get_turn_state(combat, enemy_id))
    observed = {
        'enemy_id': enemy_id,
        'hp': settled_enemy['hp_current'],
        'slots': settled_enemy['spell_slots'],
        'reaction_used': enemy_turn['reaction_used'],
        'damage': completed['damage'],
        'server_rolls': list(rolls),
        'proposal_fingerprint': proposal_fp,
        'confirm_fingerprint': confirm_fp,
        'enemy_absorptions': completed['dice_result'].get('enemy_absorptions', []),
    }
    capture(f'{case}-observed', observed)
    slot = {'prepared-lowest-slot': '1st', 'prepared-upcast': '3rd', 'known-only-sorcerer': '1st'}.get(case)
    damage = 3 if slot else 6
    assert (observed['damage'], observed['hp']) == (damage, 100 - damage), observed
    expected_slots = dict(initial_slots)
    if slot:
        expected_slots[slot] -= 1
    assert observed['slots'] == expected_slots and observed['reaction_used'] is (slot is not None), observed
    if slot:
        effect, = observed['enemy_absorptions']
        assert effect['type'] == 'absorb_elements' and effect['source'] == 'enemy_spell'
        assert effect['reactor_id'] == enemy_id and effect['slot_used'] == slot
        assert effect['spell_slot_level'] == (3 if slot == '3rd' else 1)
        assert effect['damage_type'] == 'fire' and not effect['counterspelled'] and not effect['cancelled']
    else:
        assert not observed['enemy_absorptions']
