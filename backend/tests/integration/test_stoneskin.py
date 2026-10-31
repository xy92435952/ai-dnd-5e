"""Internal executor acceptance, NOT evidence of default Stoneskin admission."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_resistance_service import apply_character_damage_resistance
from services.combat_concentration_effect_service import set_concentration_with_cleanup, _source_map
from services.stoneskin_service import apply_stoneskin, advance_stoneskin_clock
from services.concentration_identity_service import INSTANCE_KEY
from tests.integration.test_mage_armor import knight, fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def internal_stoneskin(monkeypatch):
    from services import rule_support_service as support
    original = support.spell_support
    def internal(name, spell):
        if (spell or {}).get('name_en') == 'Stoneskin':
            return support.support_entry('simplified', 'INTERNAL EXECUTOR TEST ONLY', combat_mode='action')
        return original(name, spell)
    monkeypatch.setattr(support, 'spell_support', internal)


async def prepare(db, fixture):
    _, hero, _, _ = fixture
    url, body = await knight(db, fixture)
    hero.level = 19
    hero.equipment = {'gear': [{'name': 'Diamond Dust (100 gp)', 'quantity': 2}], 'gold': 321,
        'armor': [{'name': 'Chain Mail', 'equipped': True}]}
    hero.derived = calc_derived('Fighter', 19, hero.ability_scores, hero.subclass, equipment=hero.equipment)
    hero.known_spells = hero.prepared_spells = ['石皮', '消除魔法']
    hero.spell_slots = {'4th': 2, '3rd': 3}
    await db.commit()
    return url, {**body, 'spell_name': '石皮', 'spell_level': 4}


async def friend(db, fixture):
    from models import Character
    session, hero, combat, _ = fixture
    ally = Character(name='Stone ally', user_id=hero.user_id, session_id=session.id, is_player=True,
        char_class='Wizard', race='Human', level=7, hp_current=50, ability_scores=hero.ability_scores,
        derived=calc_derived('Wizard', 7, hero.ability_scores), equipment={}, conditions=[], condition_durations={})
    db.add(ally)
    await db.flush()
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 5, 'y': 6}}
    await db.commit()
    return ally


def dust(hero):
    return sum(i.get('quantity', 1) for i in hero.equipment.get('gear', [])
               if isinstance(i, dict) and i.get('name') == 'Diamond Dust (100 gp)')


async def consent_to(client, fixture, target, *, target_headers=None):
    session, hero, combat, headers = fixture
    url = f'/game/combat/{session.id}/spell-consent'
    body = {'combat_id': combat.id, 'caster_id': hero.id, 'target_id': target.id,
            'action': 'request', 'request_id': str(uuid4()), 'expected_version': 0}
    requested = await client.post(url, headers=headers, json=body)
    assert requested.status_code == 200, requested.text
    accepted = await client.post(url, headers=target_headers or headers,
        json={**body, 'request_id': str(uuid4()), 'action': 'accept', 'expected_version': requested.json()['version']})
    assert accepted.status_code == 200, accepted.text
    return body, accepted.json()


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_default_admission_remains_blocked(client, db_session, fighter_battle, route):
    _, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    if route == 'ready-action':
        body.update(action_type='spell', trigger='target_moves')
    before = deepcopy((hero.equipment, hero.spell_slots))
    response = await client.post(url+'/'+route, headers=headers, json=body)
    assert response.status_code == 400 and '内部验收' in response.json()['detail'], response.text
    await db_session.refresh(hero)
    assert (hero.equipment, hero.spell_slots) == before and not hero.concentration


@pytest.mark.parametrize('two_stage', [False, True])
@pytest.mark.parametrize('self_target', [False, True])
async def test_real_cast_cost_resistance_and_replay(client, db_session, fighter_battle, internal_stoneskin,
        two_stage, self_target):
    _, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    target = hero if self_target else await friend(db_session, fighter_battle)
    if not self_target:
        await consent_to(client, fighter_battle, target)
    body['target_id'] = target.id
    endpoint = '/spell'
    if two_stage:
        proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        await db_session.refresh(hero)
        assert dust(hero) == 2 and hero.spell_slots['4th'] == 2
        body = {'pending_spell_id': proposal.json()['pending_spell_id']}
        endpoint = '/spell-confirm'
    responses = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=body) for _ in range(2)))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    for entity in (hero, target, combat):
        await db_session.refresh(entity)
    assert dust(hero) == 1 and hero.equipment['gold'] == 321 and hero.spell_slots['4th'] == 1
    assert target.conditions.count('stoneskin') == 1 and target.condition_durations['stoneskin']['duration_rounds'] == 600
    assert combat.turn_states[hero.id]['action_used']
    for kind in ('slashing', 'piercing', 'bludgeoning'):
        assert apply_character_damage_resistance(target, 9, kind, magical=False) == (4, True)
        for magic in (True, None):
            assert apply_character_damage_resistance(target, 9, kind, magical=magic) == (9, False)
    assert apply_character_damage_resistance(target, 9, 'fire', magical=False) == (9, False)
    snap = (await client.get(url, headers=headers)).json()
    assert 'stoneskin' in snap['entities'][target.id]['conditions']
    assert INSTANCE_KEY not in snap['entities'][hero.id]['class_resources']


@pytest.mark.parametrize('invalid', ['material', 'pouch', 'gold', 'enemy', 'many', 'dead', 'range', 'wall', 'silenced'])
async def test_rejects_before_any_cost(client, db_session, fighter_battle, internal_stoneskin, invalid):
    _, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    if invalid in ('material', 'pouch', 'gold'):
        hero.equipment = {'gear': ['Component Pouch'] if invalid == 'pouch' else [], 'gold': 10000}
    elif invalid in ('dead', 'silenced'):
        hero.conditions = [invalid]
    elif invalid == 'enemy':
        body['target_id'] = 'target'
    elif invalid == 'many':
        body.update(target_ids=[hero.id, 'target'], target_id=None)
    else:
        ally = await friend(db_session, fighter_battle)
        await consent_to(client, fighter_battle, ally)
        await db_session.refresh(combat)
        body['target_id'] = ally.id
        if invalid == 'range':
            combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 12, 'y': 6}}
        else:
            combat.grid_data = {**combat.grid_data, '5_6': 'wall'}
    await db_session.commit()
    before = deepcopy((hero.equipment, hero.spell_slots, hero.class_resources))
    response = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(hero)
    assert (hero.equipment, hero.spell_slots, hero.class_resources) == before


@pytest.mark.parametrize('after_commit', [False, True])
async def test_atomic_consumption_and_original_retry(client, db_session, fighter_battle, internal_stoneskin,
        monkeypatch, after_commit):
    from api.combat import spell_rolls
    _, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    confirmation = {'pending_spell_id': proposal.json()['pending_spell_id']}
    original = spell_rolls.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('stone response lost')
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='stone response lost'):
        await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    await db_session.refresh(hero)
    assert dust(hero) == (1 if after_commit else 2)
    assert ('stoneskin' in hero.conditions) is after_commit
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', original)
    retry = await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    assert retry.status_code == 200, retry.text
    await db_session.refresh(hero)
    assert dust(hero) == 1 and hero.spell_slots['4th'] == 1 and 'stoneskin' in hero.conditions


async def test_unpaid_confirmation_rechecks_materials(client, db_session, fighter_battle, internal_stoneskin):
    _, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    confirmation = {'pending_spell_id': proposal.json()['pending_spell_id']}
    hero.equipment = {'gear': [], 'gold': 999}
    await db_session.commit()
    rejected = await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    assert rejected.status_code == 200 and rejected.json()['cancelled'], rejected.text
    assert '缺少施法材料' in rejected.json()['narration']
    assert (await client.post(url+'/spell-confirm', headers=headers, json=confirmation)).json() == rejected.json()
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 2 and not hero.concentration


async def test_independent_clocks_and_replacement(db_session, fighter_battle):
    from services.combat_condition_duration_service import tick_character_conditions
    session, first, _, _ = fighter_battle
    second = await friend(db_session, fighter_battle)
    for caster in (first, second):
        await set_concentration_with_cleanup(db_session, session, caster, '石皮')
        apply_stoneskin(caster, second, spell_level=4)
        if caster is first:
            await advance_stoneskin_clock(db_session, session, first, elapsed_rounds=500)
    await db_session.commit()
    await db_session.refresh(first)
    await db_session.refresh(second)
    tick_character_conditions(second, elapsed_rounds=600)
    assert len(_source_map(second)['stoneskin']) == 2  # target never owns these clocks
    assert apply_character_damage_resistance(second, 9, 'slashing', magical=False) == (4, True)
    await advance_stoneskin_clock(db_session, session, first, elapsed_rounds=100)
    assert first.concentration is None and second.concentration == '石皮'
    assert second.condition_durations['stoneskin']['duration_rounds'] == 600
    await advance_stoneskin_clock(db_session, session, second, elapsed_rounds=599)
    assert second.condition_durations['stoneskin']['duration_rounds'] == 1
    await set_concentration_with_cleanup(db_session, session, second, '祝福')
    await advance_stoneskin_clock(db_session, session, second, elapsed_rounds=1000)
    assert second.concentration == '祝福' and 'stoneskin' not in second.conditions


async def test_casting_turn_and_world_time_expire_once(client, db_session, fighter_battle, internal_stoneskin, combat_turn_intent):
    from services.character_rest_service import advance_character_time_in_session
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    ally = await friend(db_session, fighter_battle)
    await consent_to(client, fighter_battle, ally)
    body['target_id'] = ally.id
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    end = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert end.status_code == 200, end.text
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert ally.condition_durations['stoneskin']['duration_rounds'] == 599
    await advance_character_time_in_session(db_session, session, hero, 59)
    await advance_character_time_in_session(db_session, session, ally, 59)
    assert ally.condition_durations['stoneskin']['duration_rounds'] == 9
    await advance_character_time_in_session(db_session, session, hero, 1)
    await db_session.commit()
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert not hero.concentration and 'stoneskin' not in ally.conditions
    assert dust(hero) == 1  # ending never refunds consumed material


async def test_ai_paid_executor_and_caster_clock(client, db_session, fighter_battle, internal_stoneskin, monkeypatch):
    from tests.integration.test_ai_control_handoff_budget import setup, control
    _, hero, combat, headers = fighter_battle
    url, _ = await prepare(db_session, fighter_battle)
    _, base, decision = await setup(client, db_session, fighter_battle, monkeypatch)
    decision.return_value = {'action_type': 'spell', 'action_name': '石皮', 'spell_level': 4,
        'target_id': hero.id, '_planned': True}
    await control(client, fighter_battle, 'ai')
    response = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert dust(hero) == 1 and hero.spell_slots['4th'] == 1
    assert hero.condition_durations['stoneskin']['duration_rounds'] == 599
    assert combat.turn_states[hero.id]['action_used']


async def test_dispel_ends_actual_cast_and_concentration(client, db_session, fighter_battle, internal_stoneskin):
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    ally = await friend(db_session, fighter_battle)
    await set_concentration_with_cleanup(db_session, session, ally, '石皮')
    apply_stoneskin(ally, hero, spell_level=4)
    await db_session.commit()
    body.update(spell_name='消除魔法', spell_level=4)
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert 'stoneskin' not in hero.conditions and not ally.concentration
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 1


@pytest.mark.parametrize('release', [True, False])
async def test_ready_pays_on_declaration_without_starting_effect_clock(client, db_session, fighter_battle,
        internal_stoneskin, combat_turn_intent, release):
    from services.character_control_service import set_character_control
    from tests.ready_trigger_helpers import post_with_ready_release
    session, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    ally = await friend(db_session, fighter_battle)
    set_character_control(session, ally, user_id=hero.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': ally.id, 'name': ally.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 4, 'y': 6}}
    await db_session.commit()
    body.update(action_type='spell', trigger='target_moves', target_id=ally.id)
    await consent_to(client, fighter_battle, ally)
    declared = await client.post(url+'/ready-action', headers=headers, json=body)
    assert declared.status_code == 200, declared.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert dust(hero) == 1 and hero.spell_slots['4th'] == 1
    assert combat.turn_states[hero.id]['ready_action']['material_cost']['consumed'] is True
    assert not hero.class_resources[INSTANCE_KEY].get('timed_effect')
    await advance_stoneskin_clock(db_session, session, hero, elapsed_rounds=1000)
    assert hero.concentration and 'stoneskin' not in ally.conditions
    hero.equipment = {'gear': [], 'gold': 321}
    if not release:
        await set_concentration_with_cleanup(db_session, session, hero, None)
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    moved = await post_with_ready_release(client, url, '/move', headers=headers,
        json={'entity_id': ally.id, 'to_x': 5, 'to_y': 6, **await combat_turn_intent(session.id)})
    assert moved.status_code == 200, moved.text
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert hero.spell_slots['4th'] == 1 and hero.equipment == {'gear': [], 'gold': 321}
    assert ('stoneskin' in ally.conditions) is release
    if release:
        assert ally.condition_durations['stoneskin']['duration_rounds'] == 600
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).status_code == 200


async def test_multiplayer_permission_and_reload(client, db_session, fighter_battle, internal_stoneskin):
    from api.auth import create_token
    from models import User, SessionMember
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    ally = await friend(db_session, fighter_battle)
    guest = User(username='stoneskin-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    ally.user_id = guest.id
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    await db_session.commit()
    body['target_id'] = ally.id
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    await consent_to(client, fighter_battle, ally, target_headers=guest_headers)
    forbidden = await client.post(url+'/spell', headers=guest_headers, json=body)
    assert forbidden.status_code == 403, forbidden.text
    response = await client.post(url+'/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    for auth in (headers, guest_headers):
        snap = (await client.get(url, headers=auth)).json()
        assert snap['entities'][ally.id]['condition_durations']['stoneskin']['duration_rounds'] == 600
        assert INSTANCE_KEY not in snap['entities'][hero.id]['class_resources']
    await db_session.refresh(hero)
    assert dust(hero) == 1


async def test_proposal_invalidated_touch_cancels_without_cost(client, db_session, fighter_battle, internal_stoneskin):
    _, hero, combat, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    ally = await friend(db_session, fighter_battle)
    await consent_to(client, fighter_battle, ally)
    body['target_id'] = ally.id
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 15, 'y': 6}}
    await db_session.commit()
    response = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': proposal.json()['pending_spell_id']})
    assert response.status_code == 200 and response.json()['cancelled'], response.text
    await db_session.refresh(hero)
    assert dust(hero) == 2 and hero.spell_slots['4th'] == 2 and not hero.concentration


async def test_shop_material_is_not_a_use_item_and_cast_consumes_purchased_quantity(client, db_session,
        fighter_battle, internal_stoneskin):
    from tests.integration.test_inventory_endpoints import _command_request
    from services.dnd_data import SHOP_GEAR
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    session.combat_active = False
    hero.equipment = {'gear': [], 'gold': 250}
    await db_session.commit()
    buy = await _command_request(client, 'post', f'/characters/{hero.id}/shop/buy', headers=headers,
        json={'item_name': 'Diamond Dust (100 gp)', 'item_category': 'gear', 'quantity': 2})
    assert buy.status_code == 200 and buy.json()['gold_remaining'] == 50, buy.text
    assert not SHOP_GEAR['Diamond Dust (100 gp)']['consumable']
    await db_session.refresh(session)
    session.combat_active = True
    await db_session.commit()
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert dust(hero) == 1 and hero.equipment['gold'] == 50


@pytest.mark.parametrize('magic', [False, True])
@pytest.mark.parametrize('keep_concentration', [False, True])
async def test_actual_cast_then_enemy_attack_uses_origin(client, db_session, fighter_battle,
        internal_stoneskin, combat_turn_intent, combat_server_dice, monkeypatch, magic, keep_concentration):
    from unittest.mock import AsyncMock
    session, hero, _, headers = fighter_battle
    url, body = await prepare(db_session, fighter_battle)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['actions'] = [{'name': 'Test strike', 'type': 'melee_attack', 'attack_bonus': 20,
        'damage_dice': '1d10', 'damage_type': 'slashing', 'magical': magic}]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 0}
    await db_session.commit()
    cast = await client.post(url+'/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    await db_session.refresh(hero)
    hp = hero.hp_current
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={
        'action_type': 'attack', 'target_id': hero.id, 'action_name': 'Test strike', '_planned': True}))
    combat_server_dice(d20=[15, 20 if keep_concentration else 1], damage=[9])
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': f'1:1:target'})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.hp_current == hp - (9 if magic else 4), result.text
    assert ('stoneskin' in hero.conditions) is keep_concentration
    assert bool(hero.concentration) is keep_concentration


async def test_dispelling_newer_source_reveals_older_live_clock(db_session, fighter_battle):
    from services.dispel_magic_service import spell_sources, end_spell_source
    session, first, _, _ = fighter_battle
    second = await friend(db_session, fighter_battle)
    await set_concentration_with_cleanup(db_session, session, first, '石皮')
    apply_stoneskin(first, second, spell_level=4)
    await advance_stoneskin_clock(db_session, session, first, elapsed_rounds=400)
    await set_concentration_with_cleanup(db_session, session, second, '石皮')
    apply_stoneskin(second, second, spell_level=5)
    end_spell_source(second, next(g for g in spell_sources(second) if g['source_id'] == second.id))
    await advance_stoneskin_clock(db_session, session, second, elapsed_rounds=0)
    assert not second.concentration and first.concentration == '石皮'
    assert second.condition_durations['stoneskin']['duration_rounds'] == 200
    await advance_stoneskin_clock(db_session, session, first, elapsed_rounds=200)
    assert 'stoneskin' not in second.conditions and not first.concentration
