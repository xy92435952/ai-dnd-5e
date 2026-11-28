"""Paid NPC reaction spell slots belong to an authored world individual."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, GameLog
from schemas.authored_module import AuthoredContent
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_mending_executor import equip, start_request
from tests.integration.test_mending_targets import scene
from tests.integration.test_shield_combat_exit_lifecycle_312 import send
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
NPC = 'archive-warden'
OTHER = 'other-warden'
SITE = 'archive-hall'


@pytest.mark.parametrize('case', [
    'direct', 'separate-encounter', 'same-template', 'countered', 'long-cast', 'absorb',
    'legacy-shield', 'exploration-cast',
])
async def test_paid_enemy_reaction_slot_lasts_beyond_one_encounter(client, db_session, sample_session,
        sample_character, sample_user, sample_module, monkeypatch, recorded_dice, case):
    session, hero = sample_session, sample_character
    equip(hero)
    hero.level = 7
    hero.ability_scores = {**hero.ability_scores, 'int': 16}
    hero.derived = calc_derived('Wizard', 7, hero.ability_scores, None)
    hero.cantrips = [*hero.cantrips, 'Fire Bolt']
    hero.known_spells = hero.prepared_spells = ['Magic Missile', *(['Counterspell'] if case == 'countered' else [])]
    hero.spell_slots = {'1st': 3, '3rd': 1}

    defense = {'absorb': 'Absorb Elements', 'legacy-shield': 'Shield'}.get(case, 'Counterspell')
    slot = '3rd' if defense == 'Counterspell' else '1st'
    template = {'name': 'Archive warden', 'hp': 100, 'ac': 10, 'char_class': 'Wizard',
        'ability_scores': {'str': 10, 'dex': 10, 'int': 16}, 'spell_slots': {slot: 1},
        'known_spells': [defense], 'prepared_spells': [defense]}
    entities = {SITE: {'id': SITE, 'name': 'Archive', 'kind': 'location'}}
    if case != 'same-template':
        entities.update({key: {'id': key, 'name': template['name'], 'kind': 'npc', 'location_id': SITE,
            'state': {'hp_current': 100}} for key in (NPC, OTHER)})
    content = AuthoredContent.model_validate({'setting': 'Archive', 'plot_summary': 'Track the two wardens.',
        'scenes': [{'id': SITE, 'name': 'Archive', 'description': 'A guarded archive.', 'order': 0,
            'combat_start': {'party': [{'x': 5, 'y': 5}],
                'enemies': {NPC: [{'x': 6, 'y': 5}], OTHER: [{'x': 7, 'y': 5}]}}}],
        'monsters': [{**template, 'id': key} for key in (NPC, OTHER)],
        'gameplay_world': {'entities': entities}}, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.current_scene = 'Archive'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': SITE,
        'nodes': [{'id': SITE, 'name': 'Archive'}], 'edges': []}}
    state = read_gameplay_state(session)
    state.world.entities.update(content.gameplay_world.entities)
    write_gameplay_state(session, state)
    await db_session.commit()

    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/game/combat/{session.id}'
    roll, dice = recorded_dice

    async def begin(identity, label):
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
            'narrative': label, 'action_type': 'combat_start', 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, 'combat_trigger': True,
                'initial_enemies': [{'monster_id': identity}]}})})
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
        roll(d20=[18, 1])
        request = {'session_id': session.id, 'character_id': hero.id, 'action_text': label,
            'idempotency_key': str(uuid4())}
        started = await send(client, headers, '/game/action', request)
        assert started['combat_triggered']
        assert await send(client, headers, '/game/action', request) == started
        dm.assert_awaited_once()
        await db_session.refresh(session)
        combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
        enemy, = session.game_state['enemies']
        assert enemy['source_monster_id'] == identity
        assert combat.turn_order[0]['character_id'] == hero.id
        return combat, enemy

    async def leave(combat):
        payload = {'combat_id': combat.id, 'request_id': str(uuid4())}
        ended = await send(client, headers, url+'/end', payload)
        assert ended['combat_over'] and ended['outcome'] == 'ended'
        assert await send(client, headers, url+'/end', payload) == ended

    async def attack(combat, enemy):
        fire = case == 'absorb'
        if fire:
            roll(d20=[10], damage=[3, 3])
        else:
            roll(damage=[3])
        proposal = {'caster_id': hero.id, 'target_ids': [enemy['id']],
            'spell_name': 'Fire Bolt' if fire else 'Magic Missile', 'spell_level': 0 if fire else 1,
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
        opening = await send(client, headers, url+'/spell-roll', proposal)
        payload = {'pending_spell_id': opening['pending_spell_id']}
        return payload, await send(client, headers, url+'/spell-confirm', payload)

    original_combat, enemy = await begin(NPC, 'First encounter with the warden.')
    old_id = original_combat.id
    target = enemy['id']
    assert enemy['spell_slots'] == {slot: 1}
    long_casting = case in {'long-cast', 'exploration-cast'}
    in_exploration = case == 'exploration-cast'
    if in_exploration:
        await leave(original_combat)
        await db_session.refresh(session)
        scene(session, hero, {NPC: {'x': 6, 'y': 5}})
        await db_session.commit()
    if long_casting:
        route = f'/game/sessions/{session.id}/casting/start'
        original = start_request(session, hero, None if in_exploration else original_combat).model_dump(mode='json')
        first = await send(client, headers, route, original)
        assert first['phase'] == 'interrupted'
        await db_session.refresh(session)
        long_cast = read_gameplay_state(session).adjudication.long_castings[first['casting_id']]
        assert long_cast.interruption_reason == 'counterspelled'
        receipt_key = f"long-casting-step:{original['request_id']}"
    else:
        route = url+'/spell-confirm'
        original, first = await attack(original_combat, enemy)
        if case == 'countered':
            pending = await prompt(client, session, hero, headers)
            counter = choice(hero, original_combat, pending, spell_slot_level=3)
            countered = await send(client, headers, url+'/reaction', counter)
            assert await send(client, headers, url+'/reaction', counter) == countered
            first = await send(client, headers, route, original)
        assert first['damage'] == {'absorb': 3, 'countered': 12}.get(case, 0)
        receipt_key = f"spell-confirm:{original['pending_spell_id']}"

    async def check_original_receipt():
        replayed = await send(client, headers, route, original)
        if long_casting:
            # This route envelopes the persisted response in current transport revisions.
            revisions = {'session_revision', 'combat_revision'}
            assert {k: v for k, v in replayed.items() if k not in revisions} == {
                k: v for k, v in first.items() if k not in revisions}
        else:
            assert replayed == first

    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == {slot: 0}
    if in_exploration:
        assert target in read_gameplay_state(session).adjudication.exploration_reaction_clock.used
    else:
        await db_session.refresh(original_combat)
        assert get_turn_state(original_combat, target)['reaction_used']
    original_receipt = read_gameplay_state(session).adjudication.combat_commands[receipt_key]
    await check_original_receipt()
    if not in_exploration:
        await leave(original_combat)

    if case == 'legacy-shield':
        await db_session.refresh(session)
        legacy = deepcopy(session.game_state)
        legacy['gameplay']['adjudication'].pop('npc_spell_slots', None)
        legacy['enemies'][0]['_shield_paid_slot_levels'] = [slot]
        session.game_state = legacy
        await db_session.commit()

    if case in {'separate-encounter', 'legacy-shield'}:
        intervening, unrelated = await begin(OTHER, 'Meet a different warden with the same name.')
        assert unrelated['name'] == template['name'] and unrelated['spell_slots'] == {slot: 1}
        await leave(intervening)

    reentered, returning = await begin(NPC, 'Meet the warden again.')
    assert reentered.id != old_id
    pristine = case == 'same-template'
    public = await send(client, headers, url)
    combined_views = json.dumps((public, await send(client, headers, f'/game/sessions/{session.id}')))
    assert 'npc_spell_slots' not in combined_views and '_shield_paid_slot_levels' not in combined_views
    await check_original_receipt()
    await db_session.refresh(session)
    assert read_gameplay_state(session).adjudication.combat_commands[receipt_key] == original_receipt
    assert returning['spell_slots'] == {slot: int(pristine)}, (case, NPC, returning['spell_slots'])
    reaction_used = bool(get_turn_state(reentered, returning['id']).get('reaction_used'))
    if not in_exploration:
        assert not reaction_used
    follow, result = await attack(reentered, returning)
    assert result['damage'] == (0 if pristine else (6 if case == 'absorb' else 12))
    assert await send(client, headers, url+'/spell-confirm', follow) == result
    await db_session.refresh(session)
    await db_session.refresh(reentered)
    assert session.game_state['enemies'][0]['spell_slots'] == {slot: 0}
    assert bool(get_turn_state(reentered, returning['id']).get('reaction_used')) is (pristine or reaction_used)
    if defense == 'Counterspell':
        logs = await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))
        paid = [event for entry in logs for event in (entry.dice_result or {}).get('events', ())
            if event.get('kind') == 'paid' and event.get('caster_id') != hero.id]
        assert len(paid) == (2 if pristine else 1) and paid[0]['slot_key'] == slot
        assert dice.count((4, 3)) == (0 if pristine else (2 if case == 'countered' else 1))
