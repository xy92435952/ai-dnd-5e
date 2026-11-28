"""Native combat Shield, manual exit, world interval, and the same authored NPC's reentry."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState
from schemas.authored_module import AuthoredContent
from services import combat_condition_duration_service
from services.combat_command_service import combat_receipt
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from tests.integration.test_mage_armor_commands import command
from tests.integration.test_spell_hit_shield import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
NPC = 'shield-clock-individual'
OTHER = 'shield-clock-other'
SITE = 'shield-clock-site'


async def send(client, headers, route, body=None):
    response = await (client.get(route, headers=headers) if body is None
                       else client.post(route, headers=headers, json=body))
    assert response.status_code == 200, (route, response.status_code, response.text)
    return response.json()


def shield_state(actor):
    if isinstance(actor, dict):
        return {'id': actor['id'], 'shield': 'shield_spell' in actor['conditions'],
            'duration': deepcopy((actor.get('condition_durations') or {}).get('shield_spell')),
            'slots': deepcopy(actor['spell_slots']), 'hp': actor['hp_current']}
    return {'id': str(actor.id), 'shield': 'shield_spell' in actor.conditions,
        'duration': deepcopy((actor.condition_durations or {}).get('shield_spell')),
        'slots': deepcopy(actor.spell_slots), 'hp': actor.hp_current}


def enemy_from(session):
    return next(actor for actor in session.game_state['enemies'] if actor['source_monster_id'] == NPC)


@pytest.mark.parametrize('owner,wait,policy,exit_elapsed,probe', [
    pytest.param('npc', False, None, 1, None, id='npc-immediate-reentry'),
    pytest.param('npc', True, None, 1, None, id='npc-world-tick-reentry'),
    pytest.param('player', False, None, 1, None, id='player-immediate-reentry'),
    pytest.param('player', True, None, 1, None, id='player-world-tick-reentry'),
    pytest.param('template', False, None, 1, None, id='shared-template-immediate-reentry'),
    *[pytest.param(owner, False, policy, elapsed, None, id=f'candidate-{owner}-{policy}-{elapsed}')
      for owner in ('player', 'npc')
      for policy in ('count_final_interval', 'immediate', 'next_boundary')
      for elapsed in (0, 1)],
    pytest.param('npc', True, 'count_final_interval', 0, None, id='candidate-npc-next-world-tick'),
    pytest.param('player', True, 'next_boundary', 1, None, id='candidate-player-next-world-tick'),
    pytest.param('npc', False, 'next_boundary', 1, 'detour', id='candidate-npc-other-roster-zero-time'),
    pytest.param('npc', False, 'next_boundary', 1, 'detour-clock', id='candidate-npc-other-roster-real-time'),
    pytest.param('npc', False, 'next_boundary', 1, 'caster-first', id='candidate-npc-first-initiative'),
    pytest.param('template', False, 'next_boundary', 1, None, id='candidate-shared-template-fresh-actor'),
    pytest.param('player', False, 'next_boundary', 1, 'caster-first', id='candidate-player-first-initiative'),
])
async def test_actual_paid_shield_combat_exit_and_same_entity_reentry(client, db_session, sample_session,
        sample_character, sample_user, sample_module, combat_turn_intent, recorded_dice, monkeypatch,
        owner, wait, policy, exit_elapsed, probe):
    session, hero = sample_session, sample_character
    hero.char_class, hero.level = 'Wizard', 5
    hero.ability_scores = {**hero.ability_scores, 'int': 16}
    hero.derived = {**hero.derived, 'ac': 12, 'calculated_ac': 12, 'spell_save_dc': 14}
    hero.known_spells = hero.prepared_spells = ['Shield', 'Mage Armor', 'Magic Missile']
    hero.cantrips, hero.spell_slots = ['Fire Bolt'], {'1st': 3}
    hero.equipment, hero.conditions, hero.condition_durations = {'gear': ['Component Pouch']}, [], {}
    actor_id, sid = hero.id, session.id
    npc_actor = owner != 'player'
    entities = {SITE: {'id': SITE, 'name': 'Clock hall', 'kind': 'location'}}
    if owner != 'template':
        entities[NPC] = {'id': NPC, 'name': 'Clock guard', 'kind': 'npc', 'location_id': SITE,
                         'state': {'hp_current': 100}}
    content = AuthoredContent.model_validate({'setting': 'Clock hall', 'plot_summary': 'Confirm the same caster.',
        'scenes': [{'id': SITE, 'name': 'Clock hall', 'description': 'The original room.', 'order': 0,
            'combat_start': {'party': [{'x': 5, 'y': 5}], 'enemies': {NPC: [{'x': 6, 'y': 5}]}}}],
        'monsters': [{'id': NPC, 'name': 'Clock guard', 'hp': 100, 'ac': 15, 'char_class': 'Wizard',
            'known_spells': ['Shield'], 'prepared_spells': ['Shield'], 'spell_slots': {'1st': 1},
            'ability_scores': {'str': 14, 'dex': 10, 'int': 16}, 'multiattack': 2,
            'actions': [{'name': 'Sword', 'type': 'melee_attack', 'attack_bonus': 5,
                          'damage_dice': '1d6', 'damage_type': 'slashing'}]},
            {'id': OTHER, 'name': 'Unrelated guard', 'hp': 100, 'ac': 15}],
        'gameplay_world': {'entities': entities}},
        strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.current_scene = 'Clock hall'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': SITE,
        'nodes': [{'id': SITE, 'name': 'Clock hall'}], 'edges': []}}
    state = read_gameplay_state(session)
    state.world.entities.update(content.gameplay_world.entities)
    write_gameplay_state(session, state)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/game/combat/{sid}'
    roll, dice = recorded_dice

    async def entry(label, initiative, monster_id=NPC):
        fake_dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
            'narrative': label, 'action_type': 'combat_start',
            'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0,
                'combat_trigger': True, 'initial_enemies': [{'monster_id': monster_id}]}})})
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', fake_dm)
        roll(d20=initiative)
        payload = {'session_id': sid, 'character_id': actor_id, 'action_text': label,
                   'idempotency_key': str(uuid4())}
        result = await send(client, headers, '/game/action', payload)
        assert result['combat_triggered']
        assert await send(client, headers, '/game/action', payload) == result
        fake_dm.assert_awaited_once()
        await db_session.refresh(session)
        combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sid))
        original_world_npc = read_gameplay_state(session).world.entities.get(NPC)
        if owner == 'template':
            assert original_world_npc is None
        else:
            assert original_world_npc.location_id == SITE
        return combat

    old = await entry('Original encounter begins', [18, 1] if npc_actor else [1, 18])
    old_id = str(old.id)
    enemy_id = enemy_from(session)['id']
    if npc_actor:
        assert old.turn_order[0]['character_id'] == actor_id
        roll(damage=[3])
        prepared = await send(client, headers, url+'/spell-roll', await combat_turn_intent(sid, {
            'caster_id': actor_id, 'spell_name': 'Magic Missile', 'spell_level': 1, 'target_ids': [enemy_id]}))
        paid_route, paid_body = url+'/spell-confirm', {'pending_spell_id': prepared['pending_spell_id']}
        receipt_key = f"spell-confirm:{prepared['pending_spell_id']}"
        paid = await send(client, headers, paid_route, paid_body)
        assert paid['damage'] == 0
    else:
        assert old.turn_order[0]['character_id'] == enemy_id
        planner = AsyncMock(return_value={'action_type': 'attack', 'target_id': actor_id})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', planner)
        roll(d20=[10], damage=[3])
        start = await send(client, headers, url+'/ai-turn', await combat_turn_intent(sid))
        prompt = start['reaction_prompt']
        assert prompt['reactor_character_id'] == actor_id
        paid_route = url+'/reaction'
        paid_body = {**choice(hero, old, prompt), 'spell_slot_level': 1}
        receipt_key = f"reaction:{paid_body['pending_reaction_id']}"
        paid = await send(client, headers, paid_route, paid_body)
        assert paid['reaction_effect']['incoming_attack']['damage'] == 0
        planner.assert_awaited_once()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    original = shield_state(enemy_from(session) if npc_actor else hero)
    assert original['shield'] and original['duration']['spell_level'] == 1, (original, paid, dice)
    assert original['slots'] == {'1st': 0 if npc_actor else 2}
    assert await send(client, headers, paid_route, paid_body) == paid
    receipt = combat_receipt(session, receipt_key)
    assert receipt is not None
    reentry_order = [1, 18] if owner == 'player' else [18, 1]
    if not exit_elapsed:
        # Carry the actual paid effect into a fresh round with no actions or turns
        # spent. The tested exit must add zero elapsed time, without fake tick data.
        monkeypatch.setattr(combat_condition_duration_service, 'SHIELD_POST_COMBAT_POLICY',
            'next_boundary', raising=False)
        original_tick = world_tick(session)
        original_exit = {'combat_id': old_id, 'request_id': str(uuid4())}
        assert (await send(client, headers, url + '/end', original_exit))['combat_over']
        await db_session.refresh(session)
        assert world_tick(session) == original_tick + 1
        untouched = await entry('Enter an untouched round before the protected turn', reentry_order)
        old_id = str(untouched.id)
        await db_session.refresh(hero)
        assert shield_state(enemy_from(session) if npc_actor else hero)['shield']
    if policy is not None:
        monkeypatch.setattr(combat_condition_duration_service, 'SHIELD_POST_COMBAT_POLICY', policy, raising=False)
    before_exit = world_tick(session)
    before_exit_dice = list(dice)
    exit_body = {'combat_id': old_id, 'request_id': str(uuid4())}
    ended = await send(client, headers, url+'/end', exit_body)
    assert ended['combat_over'] and ended['outcome'] == 'ended'
    assert await send(client, headers, url+'/end', exit_body) == ended
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert not session.combat_active
    after_exit = shield_state(enemy_from(session) if npc_actor else hero)
    exit_tick = world_tick(session)
    assert exit_tick == before_exit + exit_elapsed
    assert dice == before_exit_dice and after_exit['slots'] == original['slots']
    if policy is not None:
        should_expire = policy == 'immediate' or (policy == 'count_final_interval' and exit_elapsed == 1)
        assert (after_exit['shield'], after_exit['duration'] is None) == (not should_expire, should_expire)
        if not should_expire:
            assert after_exit['duration']['spell_level'] == original['duration']['spell_level']
            assert after_exit['duration']['applied_turn_token'] is None
            assert after_exit['duration']['shield_world_expires_at_tick'] == exit_tick + 1
    detour_elapsed = int(probe == 'detour-clock')
    separate_encounter = probe in ('detour', 'detour-clock')
    if separate_encounter:
        detour = await entry('An unrelated guard is in the room', [18, 1], OTHER)
        assert all(actor['source_monster_id'] != NPC for actor in session.game_state['enemies'])
        if detour_elapsed:
            await send(client, headers, url + '/end-turn', await combat_turn_intent(sid))
        detour_exit = {'combat_id': str(detour.id), 'request_id': str(uuid4())}
        assert (await send(client, headers, url + '/end', detour_exit))['combat_over']
        await db_session.refresh(session)
        assert world_tick(session) == exit_tick + detour_elapsed
    if wait:
        advanced = await command(client, f'/characters/{actor_id}/mage-armor', headers,
            operation='cast', target_id=actor_id, spell_level=1)
        assert advanced.status_code == 200, advanced.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    before_entry = None
    if not separate_encounter:
        before_entry = shield_state(enemy_from(session) if npc_actor else hero)
    followup_elapsed = detour_elapsed + int(wait)
    assert world_tick(session) == exit_tick + followup_elapsed

    caster_first = probe == 'caster-first'
    order = reentry_order[::-1] if caster_first else reentry_order
    new = await entry('Same individuals meet again', order)
    caster_id = actor_id if owner == 'player' else enemy_from(session)['id']
    assert str(new.id) != old_id and (new.turn_order[0]['character_id'] == caster_id) is caster_first
    await db_session.refresh(hero)
    reentered = shield_state(enemy_from(session) if npc_actor else hero)
    await db_session.refresh(session)
    assert world_tick(session) == exit_tick + followup_elapsed
    assert combat_receipt(session, receipt_key) == receipt
    public = await send(client, headers, url)
    participants = [row['character_id'] for row in public['turn_order']]
    assert reentered['id'] in participants
    assert ('shield_spell' in public['entities'][reentered['id']]['conditions']) is reentered['shield']
    exploration_view = await send(client, headers, f'/game/sessions/{sid}')
    private = json.dumps((public, exploration_view))
    assert '_shield_paid_slot_levels' not in private and '_stoneskin_entities' not in private
    old_reply = await client.post(paid_route, headers=headers, json=paid_body)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert shield_state(enemy_from(session) if npc_actor else hero) == reentered
    assert combat_receipt(session, receipt_key) == receipt
    # Observe disputed boundaries while enforcing the documented world clock.
    print('C312_LIFECYCLE ' + json.dumps({'owner': owner, 'world_interval': wait,
        'ticks': [before_exit, exit_tick, world_tick(session)], 'original': original,
        'after_exit': after_exit, 'before_entry': before_entry, 'reentered': reentered,
        'roller': dice, 'original_receipt_unchanged': True, 'old_reply_status': old_reply.status_code},
        ensure_ascii=False, sort_keys=True))
    if wait:
        assert not before_entry['shield'] and before_entry['duration'] is None, (
            'Shield required expiration after one actual six-second exploration interval.', owner, before_entry)
        assert not reentered['shield'] and reentered['duration'] is None
    if npc_actor:
        assert reentered['slots'] == {'1st': int(owner == 'template')}, (
            'An explicit world NPC should keep its paid Shield slot, while a shared template creates a fresh actor.',
            owner, reentered)
    if policy is not None:
        inherited = owner != 'template' and not should_expire and not followup_elapsed and not caster_first
        assert reentered['shield'] is inherited
        assert (reentered['duration'] is not None) is inherited
        if npc_actor:
            forecast = await send(client, headers, url + '/predict', {'attacker_id': actor_id, 'target_id': caster_id})
            assert forecast['cover_bonus'] == 0
            assert forecast['effective_target_ac'] == forecast['target_ac'] + (5 if inherited else 0)
        if inherited:
            next_turn = await combat_turn_intent(sid)
            dice_before_turn = list(dice)
            if npc_actor:
                await send(client, headers, url + '/end-turn', next_turn)
            else:
                attack_plan = AsyncMock(return_value={'action_type': 'attack', 'target_id': actor_id})
                monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', attack_plan)
                monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
                roll(d20=[10, 10])
                attempted = await send(client, headers, url + '/ai-turn', next_turn)
                attack = attempted['attack_result']
                assert (attack['attack_total'], attack['target_ac'], attack['hit']) == (15, 17, False)
                assert attempted['damage'] == 0
                attack_plan.assert_awaited_once()
                dice_before_turn.extend([(20, 10), (20, 10)])
            boundary = await send(client, headers, url)
            assert boundary['turn_order'][boundary['current_turn_index']]['character_id'] == reentered['id']
            assert 'shield_spell' not in boundary['entities'][reentered['id']]['conditions']
            await db_session.refresh(session)
            await db_session.refresh(hero)
            expired = shield_state(enemy_from(session) if npc_actor else hero)
            assert not expired['shield'] and expired['duration'] is None
            assert (expired['slots'], expired['hp']) == (reentered['slots'], reentered['hp'])
            assert world_tick(session) == exit_tick + followup_elapsed and dice == dice_before_turn
            assert combat_receipt(session, receipt_key) == receipt
