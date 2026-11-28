"""Persist the paid slot of a native AI spell across separately started encounters."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState
from schemas.authored_module import AuthoredContent
from services import ai_combat_agent
from services.combat_death_save_service import turn_token
from services.combat_reaction_service import build_pending_spell_reaction
from services.combat_turn_state_service import save_turn_state
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_shield_combat_exit_lifecycle_312 import send
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
NPC = 'active-archive-warden'
SITE = 'active-archive'
STARTING_SLOTS = {'1st': 1, '2nd': 1}
PAID_SLOTS = {'1st': 1, '2nd': 0}


@pytest.mark.parametrize('case', ['direct', 'declined', 'countered', 'old-unpaid', 'same-template', 'rollback'])
async def test_paid_active_enemy_spell_slot_survives_reentry(
        client, db_session, sample_session, sample_character, sample_user, sample_module, monkeypatch, recorded_dice,
        case):
    session, hero = sample_session, sample_character
    hero.char_class, hero.level, hero.equipment = 'Wizard', 7, {}
    hero.derived = calc_derived('Wizard', hero.level, hero.ability_scores, None)
    max_hp = hero.hp_current = hero.derived['hp_max']
    hero.known_spells = hero.prepared_spells = (
        ['Counterspell'] if case in {'declined', 'countered', 'old-unpaid', 'rollback'} else [])
    hero.spell_slots = {'3rd': 1}

    entities = {SITE: {'id': SITE, 'name': 'Archive', 'kind': 'location'}}
    if case != 'same-template':
        entities[NPC] = {'id': NPC, 'name': 'Archive warden', 'kind': 'npc',
                         'location_id': SITE, 'state': {'hp_current': 100}}
    content = AuthoredContent.model_validate({
        'setting': 'Archive', 'plot_summary': 'Return to the warden after a paid spell.',
        'scenes': [{'id': SITE, 'name': 'Archive', 'description': 'A guarded archive.', 'order': 0,
            'combat_start': {'party': [{'x': 5, 'y': 5}], 'enemies': {NPC: [{'x': 6, 'y': 5}]}}}],
        'monsters': [{'id': NPC, 'name': 'Archive warden', 'hp': 100, 'ac': 10, 'char_class': 'Wizard',
            'ability_scores': {'str': 10, 'dex': 10, 'int': 16}, 'spell_slots': STARTING_SLOTS,
            'known_spells': ['Magic Missile'], 'prepared_spells': ['Magic Missile']}],
        'gameplay_world': {'entities': entities},
    }, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.current_scene = 'Archive'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': SITE,
        'nodes': [{'id': SITE, 'name': 'Archive'}], 'edges': []}}
    gameplay = read_gameplay_state(session)
    gameplay.world.entities.update(content.gameplay_world.entities)
    write_gameplay_state(session, gameplay)
    await db_session.commit()

    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/game/combat/{session.id}'
    roll, dice = recorded_dice
    planning = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'spell_level': 2, 'target_id': hero.id, 'reason': 'fixed test', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', planning)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))

    async def begin(label):
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
            'narrative': label, 'action_type': 'combat_start', 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, 'combat_trigger': True,
                            'initial_enemies': [{'monster_id': NPC}]}})})
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
        roll(d20=[1, 18])
        request = {'session_id': session.id, 'character_id': hero.id, 'action_text': label,
                   'idempotency_key': str(uuid4())}
        started = await send(client, headers, '/game/action', request)
        assert started['combat_triggered']
        dm.assert_awaited_once()
        await db_session.refresh(session)
        combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
        enemy, = session.game_state['enemies']
        assert enemy['source_monster_id'] == NPC
        assert combat.turn_order[0]['character_id'] == enemy['id']
        return combat, enemy

    first_combat, enemy = await begin('The warden casts in the first encounter.')
    old_id = first_combat.id
    assert enemy['spell_slots'] == STARTING_SLOTS
    command = {'combat_id': old_id, 'expected_turn_token': turn_token(first_combat)}
    chosen = None
    reaction = None
    result = None
    uncommitted = {}
    if case == 'old-unpaid':
        # Pre-stack saves stored an unpaid casting prompt, consumed if the player cancelled the spell.
        old_prompt = build_pending_spell_reaction(caster_id=enemy['id'], caster_name=enemy['name'],
            reactor_id=hero.id, spell_name='魔法飞弹', spell_level=2, spell_target_id=hero.id,
            decision=planning.return_value, decided_reason='fixed saved request')
        save_turn_state(first_combat, hero.id, {'pending_spell_reaction': old_prompt})
        await db_session.commit()
        pending = await prompt(client, session, hero, headers)
        assert not pending.get('instant_spell_id')
        chosen = choice(hero, first_combat, pending, spell_slot_level=3)
        reaction = await send(client, headers, url+'/reaction', chosen)
        assert reaction['reaction_effect']['spell_cancelled']
    else:
        if case == 'rollback':
            async def fail_commit(db, live_session, **kwargs):
                uncommitted['slots'] = dict(live_session.game_state['enemies'][0]['spell_slots'])
                uncommitted['ledger'] = read_gameplay_state(live_session).adjudication.npc_spell_slots
                raise RuntimeError('injected before NPC spell commit')

            with monkeypatch.context() as patch:
                patch.setattr('api.combat.ai_turn.commit_revisioned', fail_commit)
                with pytest.raises(RuntimeError, match='injected before NPC spell commit'):
                    await client.post(url+'/ai-turn', headers=headers, json=command)
            await db_session.rollback()
            await db_session.refresh(session)
            await db_session.refresh(first_combat)
            await db_session.refresh(hero)
            assert session.game_state['enemies'][0]['spell_slots'] == STARTING_SLOTS
            assert not read_gameplay_state(session).adjudication.npc_spell_slots
            assert turn_token(first_combat) == command['expected_turn_token']

        roll(damage=[3])
        started = await send(client, headers, url+'/ai-turn', command)
        if case in {'declined', 'countered', 'rollback'}:
            assert started['pending_counterspell']
            await db_session.refresh(session)
            assert session.game_state['enemies'][0]['spell_slots'] == PAID_SLOTS
            assert (await send(client, headers, url+'/ai-turn', command))['pending_counterspell']
            pending = await prompt(client, session, hero, headers)
            assert pending['spell_level'] == 2
            chosen = choice(hero, first_combat, pending, 'counterspell' if case == 'countered' else 'decline',
                **({'spell_slot_level': 3} if case == 'countered' else {}))
            reaction = await send(client, headers, url+'/reaction', chosen)
            assert reaction['damage'] == (0 if case == 'countered' else 16)
            assert not reaction.get('pending_counterspell')
            result = await send(client, headers, url+'/ai-turn', command)
            assert result['damage'] == reaction['damage']
            assert result == await send(client, headers, url+'/ai-turn', command)
        else:
            assert started['damage'] == 16 and not started.get('pending_counterspell')

    if chosen is not None:
        assert reaction == await send(client, headers, url+'/reaction', chosen)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    blocked = case in {'countered', 'old-unpaid'}
    assert hero.hp_current == (max_hp if blocked else max_hp - 16)
    assert hero.spell_slots == {'3rd': int(not blocked)}
    assert dice.count((4, 3)) == int(not blocked)
    assert planning.await_count == (0 if case == 'old-unpaid' else 2 if case == 'rollback' else 1)
    assert session.game_state['enemies'][0]['spell_slots'] == PAID_SLOTS
    if case == 'same-template':
        assert not read_gameplay_state(session).adjudication.npc_spell_slots

    end = {'combat_id': old_id, 'request_id': str(uuid4())}
    assert (await send(client, headers, url+'/end', end))['outcome'] == 'ended'
    reentered, returning = await begin('Meet the warden in a separate encounter.')
    assert reentered.id != old_id and returning['id'] != enemy['id']
    snapshot = await send(client, headers, url)
    public_session = await send(client, headers, f'/game/sessions/{session.id}')
    assert 'npc_spell_slots' not in json.dumps((snapshot, public_session))
    assert returning['spell_slots'] == (STARTING_SLOTS if case == 'same-template' else PAID_SLOTS)
    if chosen is not None:
        assert reaction == await send(client, headers, url+'/reaction', chosen)
    if result is not None:
        # AI requests are scoped to their original combat, unlike a paid player reaction receipt.
        stale = await client.post(url+'/ai-turn', headers=headers, json=command)
        assert stale.status_code == 409, stale.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == returning['spell_slots']
    if case != 'same-template':
        assert read_gameplay_state(session).adjudication.npc_spell_slots[NPC] == {'2nd': 0}
    if case == 'rollback':
        assert uncommitted == {'slots': PAID_SLOTS, 'ledger': {NPC: {'2nd': 0}}}
