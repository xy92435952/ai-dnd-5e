"""Real spell commands, state reloads and durable receipts for R2 B05."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest

from services.combat_spell_effect_service import _apply_condition_to_enemy
from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, battle, monkeypatch, *, level=5, d20=11):
    session, hero, combat, headers = battle
    hero.level, hero.subclass = 19, 'Eldritch Knight'
    hero.ability_scores = {**hero.ability_scores, 'int': 18}
    hero.derived = calc_derived('Fighter', 19, hero.ability_scores, hero.subclass)
    hero.known_spells = hero.prepared_spells = ['消除魔法']
    hero.spell_slots = {'3rd': 3, '4th': 1}
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    _apply_condition_to_enemy(target, 'blessed', 10, caster_id='other-caster', spell_name='Bless',
        spell_level=level, is_concentration=True)
    session.game_state = state
    await db.commit()
    roller = Mock(return_value={'rolls': [d20], 'total': d20, 'notation': '1d20'})
    monkeypatch.setattr('services.dnd_rules.roll_dice', roller)
    return f'/game/combat/{session.id}', {'combat_id': combat.id, 'caster_id': hero.id,
        'entity_id': hero.id, 'expected_turn_token': f'1:0:{hero.id}', 'request_id': str(uuid4()),
        'spell_name': '消除魔法', 'spell_level': 3, 'target_id': 'target'}, roller


@pytest.mark.parametrize('two_stage', [False, True])
@pytest.mark.parametrize('mode', ['success', 'failed', 'unknown', 'upcast', 'empty'])
async def test_real_ek_cast_reload_and_replay(client, db_session, fighter_battle, monkeypatch, two_stage, mode):
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch,
        level=None if mode == 'unknown' else 4 if mode == 'upcast' else 5,
        d20=7 if mode == 'failed' else 11)
    if mode == 'upcast':
        body['spell_level'] = 4
    if mode == 'empty':
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'conditions': [], 'condition_durations': {}, 'condition_sources': {}}]}
        await db_session.commit()
    if two_stage:
        proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        body, endpoint = {'pending_spell_id': proposal.json()['pending_spell_id']}, '/spell-confirm'
    else:
        endpoint = '/spell'
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    calls = roller.call_count
    repeated = await client.post(url+endpoint, headers=headers, json=body)
    assert repeated.status_code == 200 and repeated.json() == first.json(), repeated.text
    assert roller.call_count == calls
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert hero.spell_slots == ({'3rd': 3, '4th': 0} if mode == 'upcast' else {'3rd': 2, '4th': 1})
    assert combat.turn_states[hero.id]['action_used']
    assert combat.turn_states[hero.id]['war_magic_ready']  # EK 18+: a leveled action spell qualifies.
    assert ('blessed' in session.game_state['enemies'][0]['conditions']) == (mode in {'failed', 'unknown'})
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    assert ('blessed' in snapshot.json()['entities']['target']['conditions']) == (mode in {'failed', 'unknown'})
    text = str(first.json())
    assert 'dispel_results' in text
    if mode == 'failed':
        assert 'failed' in text and "'total': 11" in text  # INT +4, no +6 proficiency.


async def test_parallel_duplicate_does_not_roll_or_spend_twice(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    replies = await asyncio.gather(*(client.post(url+'/spell', headers=headers, json=body) for _ in range(2)))
    assert replies[0].status_code == replies[1].status_code == 200
    assert replies[0].json() == replies[1].json()
    assert roller.call_count == 1
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 2


@pytest.mark.parametrize('after_commit', [False, True])
async def test_confirmation_fault_retry_recovers_original_result(client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.combat import spell_rolls
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    body = {'pending_spell_id': proposed.json()['pending_spell_id']}
    original = spell_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('dispel response lost')
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='dispel response lost'):
        await client.post(url+'/spell-confirm', headers=headers, json=body)
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots['3rd'] == (2 if after_commit else 3)
    assert ('blessed' not in session.game_state['enemies'][0]['conditions']) is after_commit
    count = roller.call_count
    retry = await client.post(url+'/spell-confirm', headers=headers, json=body)
    assert retry.status_code == 200, retry.text
    assert roller.call_count == count + (0 if after_commit else 1)
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 2


@pytest.mark.parametrize('invalid', ['missing', 'many', 'foreign', 'range', 'plane', 'wall', 'silence'])
async def test_invalid_targets_never_pay(client, db_session, fighter_battle, monkeypatch, invalid):
    from models import Character
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    if invalid == 'missing':
        body['target_id'] = None
    elif invalid == 'many':
        body.update(target_id=None, target_ids=[hero.id, 'target'])
    elif invalid == 'foreign':
        stranger = Character(user_id=hero.user_id, name='Other save', race='Human', char_class='Wizard', level=5, hp_current=20,
            ability_scores=hero.ability_scores, derived=hero.derived)
        db_session.add(stranger)
        await db_session.flush()
        body['target_id'] = stranger.id
        combat.entity_positions = {**combat.entity_positions, stranger.id: {'x': 6, 'y': 5}}
    elif invalid == 'range':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 35, 'y': 5}}
    elif invalid == 'plane':
        hero.class_resources = {**hero.class_resources, 'current_plane': 'ethereal'}
    elif invalid == 'wall':
        combat.grid_data = {'6_5': 'wall'}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    else:
        hero.conditions = ['silenced']
    await db_session.commit()
    reply = await client.post(url+'/spell', headers=headers, json=body)
    assert reply.status_code in {400, 403}, reply.text
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 3 and not roller.called


async def test_blinded_caster_can_dispel_without_sight(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, body, _ = await setup(db_session, fighter_battle, monkeypatch, level=3)
    hero.conditions = ['blinded']
    combat.grid_data = {'6_5': {'type': 'fog', 'blocks_sight': True}}
    await db_session.commit()
    reply = await client.post(url+'/spell', headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    await db_session.refresh(session)
    assert 'blessed' not in session.game_state['enemies'][0]['conditions']


async def test_proposal_revalidates_range_before_payment(client, db_session, fighter_battle, monkeypatch):
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 35, 'y': 5}}
    await db_session.commit()
    reply = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': proposed.json()['pending_spell_id']})
    assert reply.status_code == 200 and reply.json()['cancelled'], reply.text
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 3 and not roller.called


async def test_ai_cast_uses_shared_effect_and_one_slot(client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_ai_control_handoff_budget import setup as ai_setup, control
    session, hero, combat, headers = fighter_battle
    url, body, _ = await setup(db_session, fighter_battle, monkeypatch, level=3)
    _, base, decisions = await ai_setup(client, db_session, fighter_battle, monkeypatch)
    decisions.return_value = {'action_type': 'spell', 'action_name': '消除魔法', 'spell_level': 3,
        'target_id': 'target', '_planned': True}
    await control(client, fighter_battle, 'ai')
    request = {'expected_turn_token': base['expected_turn_token'], 'request_id': str(uuid4())}
    first = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert hero.spell_slots['3rd'] == 2
    assert 'blessed' not in session.game_state['enemies'][0]['conditions']
    assert combat.turn_states[hero.id]['action_used']
    from sqlalchemy import select
    from models import GameLog
    logs = (await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars().all()
    assert any('dispel_results' in str(log.dice_result) for log in logs)


async def test_ready_release_pays_once_and_keeps_other_targets(client, db_session, shield_battle,
        monkeypatch, combat_turn_intent):
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.combat_spell_effect_service import _apply_condition_to_character
    session, caster, combat, headers, _, ward = shield_battle
    url, _, _ = await setup(db_session, shield_battle[:4], monkeypatch, level=3)
    _apply_condition_to_character(ward, 'blessed', 10, caster_id='other-caster', spell_name='Bless',
        is_concentration=True, spell_level=3)
    ward.concentration = 'Bless'
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    ready = await client.post(url+'/ready-action', headers=headers, json={'entity_id': caster.id,
        'action_type': 'spell', 'target_id': ward.id, 'trigger': 'target_moves',
        'spell_name': '消除魔法', 'spell_level': 3, 'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    await db_session.refresh(caster)
    assert caster.spell_slots['3rd'] == 2
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    body = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert result.status_code == 200, result.text
    replay = await client.post(url+'/move', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result.json()
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert 'blessed' not in ward.conditions and ward.concentration == 'Bless'
    assert 'blessed' in session.game_state['enemies'][0]['conditions']
    assert caster.spell_slots['3rd'] == 2 and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert 'dispel_results' in str(result.json())


async def test_multiplayer_unauthorized_caster_cannot_spend_then_owner_can(client, db_session, fighter_battle, monkeypatch):
    from api.auth import create_token
    from models import User, SessionMember
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    guest = User(username='dispel-observer', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    foreign_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    forbidden = await client.post(url+'/spell', headers=foreign_headers, json=body)
    assert forbidden.status_code == 403, forbidden.text
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 3 and not roller.called
    allowed = await client.post(url+'/spell', headers=headers, json=body)
    assert allowed.status_code == 200, allowed.text


async def test_enemy_ai_dispels_party_armor_with_its_own_slot(client, db_session, fighter_battle, monkeypatch):
    from unittest.mock import AsyncMock
    from services.mage_armor_service import apply_mage_armor
    from services import ai_combat_agent
    session, hero, combat, headers = fighter_battle
    url, _, _ = await setup(db_session, fighter_battle, monkeypatch)
    hero.equipment = {}
    apply_mage_armor(hero, hero.id, spell_level=1)
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy.update(known_spells=['消除魔法'], spell_slots={'3rd': 2},
        derived={**enemy['derived'], 'spell_ability': 'int', 'ability_modifiers': {'int': 4}})
    session.game_state = state
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'spell', 'action_name': '消除魔法', 'spell_level': 3, 'target_id': hero.id, '_planned': True}))
    response = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target', 'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    assert 'mage_armor' not in hero.conditions and hero.spell_slots['3rd'] == 3
