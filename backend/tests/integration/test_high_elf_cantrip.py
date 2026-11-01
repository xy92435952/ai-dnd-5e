"""2014 racial learning uses real create/learn/cast commands and original receipts."""
import asyncio
from copy import deepcopy
from uuid import uuid4
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException
from models import Character
from services.racial_cantrip_service import learn, learned
from services.cantrip_source_service import bind_spell, spell_derived, CAST_KEY
from services.spell_service import spell_service
from tests.integration.test_third_caster_endpoints import created_knight, _prepare_battle  # noqa: F401
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_mending_metamagic import finish

pytestmark = pytest.mark.integration


async def elf(client, db, fixture, spell='Fire Bolt', **overrides):
    _, headers, base = fixture
    payload = {**base, 'name': '高等精灵学徒', 'race': 'Elf', 'char_class': 'Fighter',
        'subclass': None, 'level': 1, 'cantrips': [], 'known_spells': [], 'unrestricted_spells': [],
        **({'racial_cantrip': spell} if spell is not None else {}), **overrides}
    response = await client.post('/characters/create', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return await db.get(Character, response.json()['id']), headers, payload


@pytest.mark.parametrize('spell', ['Mending', 'Fire Bolt', 'Poison Spray', 'Light', 'Mage Hand',
    'Minor Illusion', 'Ray of Frost', 'Shocking Grasp', 'Acid Splash', 'Chill Touch',
    'Dancing Lights', 'Prestidigitation', 'Toll the Dead'])
async def test_create_all_registered_choices_separate_from_class_quota(client, db_session, created_knight, spell):
    c, h, _ = await elf(client, db_session, created_knight, spell)
    assert c.cantrips == [] and c.known_spells == [] and c.spell_slots == {}
    record = deepcopy(c.class_resources['racial_cantrip'])
    snapshot = await client.get(f'/characters/{c.id}', headers=h)
    assert snapshot.status_code == 200, snapshot.text
    view = snapshot.json()['racial_cantrip_learning']
    assert view['selected']['spell_id'] == record['spell_id'] and view['ability'] == 'int'
    preview = snapshot.json()['derived']['cantrip_casting'][view['selected']['name']]
    assert preview['spell_attack_bonus'] == 5 and preview['spell_save_dc'] == 13
    assert preview['learning_source'] == 'racial:high_elf'
    assert spell_service.get(view['selected']['name']) is not None
    from services.subclass_choice_service import preserve_learned_resources
    assert preserve_learned_resources(c, {})['racial_cantrip'] == record
    advanced = await client.post(f'/characters/{c.id}/level-up', headers=h,
        json={'request_id': str(uuid4()), 'expected_level': 1})
    assert advanced.status_code == 200, advanced.text
    await db_session.refresh(c)
    assert c.class_resources['racial_cantrip'] == record and c.cantrips == []


@pytest.mark.parametrize('overrides', [{'race': 'Human'}, {'racial_cantrip': 'Sacred Flame'},
    {'racial_cantrip': 'Magic Missile'}, {'racial_cantrip': 'invented'},
    {'racial_cantrip': 'Toll the Dead', 'spell_sources': {'allowed_books': ['PHB2014']}}])
async def test_invalid_learning_cannot_bypass_race_list_or_book_policy(client, db_session, created_knight, overrides):
    _, h, payload = await elf(client, db_session, created_knight)
    denied = await client.post('/characters/create', headers=h, json={**payload, **overrides})
    assert denied.status_code == 400, denied.text


@pytest.mark.parametrize('bound', [False, True])
async def test_old_save_is_unchosen_until_one_time_private_command(client, db_session, created_knight, sample_session, bound):
    c, h, _ = await elf(client, db_session, created_knight, None)
    if bound:
        c.session_id = sample_session.id; sample_session.player_character_id = c.id
        await db_session.commit()
    before = deepcopy(c.class_resources)
    snapshot = await client.get(f'/characters/{c.id}', headers=h)
    assert snapshot.json()['racial_cantrip_learning']['selected'] is None
    await db_session.refresh(c)
    assert c.class_resources == before
    req = {'request_id': str(uuid4()), 'expected_level': 1, 'racial_cantrip': '5e_2014:spell:fire-bolt',
        **({'expected_session_revision': sample_session.session_revision or 0} if bound else {})}
    url = f'/characters/{c.id}/racial-cantrip'
    a, b = await asyncio.gather(*(client.post(url, headers=h, json=req) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    await db_session.refresh(c)
    assert learned(c)['name'] == '火焰射线' and c.cantrips == []
    for change in ({'racial_cantrip': 'Light'}, {'request_id': str(uuid4())}):
        denied = await client.post(url, headers=h, json={**req, **change})
        assert denied.status_code == 409, denied.text


@pytest.mark.parametrize('spell,attack', [('Fire Bolt', True), ('Poison Spray', False)])
@pytest.mark.parametrize('multiplayer', [False, True])
async def test_actual_cast_uses_intelligence_and_replays_without_a_slot(client, db_session, created_knight,
        sample_session, sample_user, combat_server_dice, spell, attack, multiplayer):
    c, h, _ = await elf(client, db_session, created_knight, spell)
    c.equipment = {}
    combat = await _prepare_battle(db_session, c, sample_session, sample_user, multiplayer)
    combat.entity_positions = {c.id: {'x': 5, 'y': 5}, 'target': {'x': 6, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[3])
    req = {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': c.id,
        'expected_turn_token': f'1:0:{c.id}', 'spell_name': spell, 'spell_level': 0, 'target_id': 'target'}
    url = f'/game/combat/{sample_session.id}'
    first = await client.post(url+'/spell-roll', headers=h, json=req)
    assert first.status_code == 200, first.text
    if not attack: assert first.json()['save_dc'] == 13
    bar = await client.get(url+'/skill-bar', headers=h, params={'entity_id': c.id})
    assert bar.status_code == 200, bar.text
    assert any(item['k'] == 'spell' and item['available'] for item in bar.json()['bar'])
    await db_session.refresh(combat)
    pending = combat.turn_states[c.id]['pending_spell']
    assert pending[CAST_KEY]['source']['id'] == 'racial:high_elf'
    confirm = {'pending_spell_id': first.json()['pending_spell_id']}
    a, b = await asyncio.gather(*(client.post(url+'/spell-confirm', headers=h, json=confirm) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    if attack: assert a.json()['dice_detail']['attack_roll']['attack_total'] == 17
    await db_session.refresh(c); await db_session.refresh(combat)
    assert c.spell_slots == {} and combat.turn_states[c.id]['action_used']
    c.class_resources = {}; await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=h, json=confirm)).json() == a.json()


async def test_lost_unpaid_origin_cancels_without_switching_to_class(client, db_session, created_knight,
        sample_session, sample_user):
    c, h, _ = await elf(client, db_session, created_knight)
    c.equipment = {}; combat = await _prepare_battle(db_session, c, sample_session, sample_user, False)
    req = {'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': c.id,
        'expected_turn_token': f'1:0:{c.id}', 'spell_name': 'Fire Bolt', 'spell_level': 0, 'target_id': 'target'}
    url = f'/game/combat/{sample_session.id}'
    first = await client.post(url+'/spell-roll', headers=h, json=req)
    assert first.status_code == 200, first.text
    c.cantrips = ['Fire Bolt']; c.class_resources = {}; await db_session.commit()
    done = await client.post(url+'/spell-confirm', headers=h, json={'pending_spell_id': first.json()['pending_spell_id']})
    assert done.status_code == 200 and done.json()['cancelled'], done.text
    await db_session.refresh(combat)
    assert not combat.turn_states[c.id].get('action_used')


@pytest.mark.parametrize('stage', ['before', 'after'])
async def test_learning_commit_failure_recovers_original_request(client, db_session, created_knight, monkeypatch, stage):
    c, h, _ = await elf(client, db_session, created_knight, None)
    req = {'request_id': str(uuid4()), 'expected_level': 1, 'racial_cantrip': 'Mending'}
    url = f'/characters/{c.id}/racial-cantrip'
    original = AsyncSession.commit; faulted = False
    async def fault(db):
        nonlocal faulted
        if not faulted:
            faulted = True
            if stage == 'after': await original(db)
            raise HTTPException(503, 'isolated commit fault')
        return await original(db)
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fault)
        failed = await client.post(url, headers=h, json=req)
        assert failed.status_code == 503, failed.text
    result = await client.post(url, headers=h, json=req)
    assert result.status_code == 200, result.text
    assert (await client.post(url, headers=h, json=req)).json() == result.json()
    await db_session.refresh(c)
    assert learned(c)['name'] == '修复术'


async def test_source_choice_and_paid_ability_snapshot_are_not_global_class_changes(client, db_session, created_knight):
    c, _, _ = await elf(client, db_session, created_knight)
    spell = spell_service.get('火焰射线')
    original = deepcopy(spell)
    bound = bind_spell(c, spell, spell_name='Fire Bolt')
    assert spell_derived(c, bound)['spell_attack_bonus'] == 5
    c.ability_scores = {**c.ability_scores, 'int': 3}; c.class_resources = {}; c.cantrips = ['Fire Bolt']
    paid = bind_spell(c, spell, saved=bound[CAST_KEY], paid=True)
    assert spell_derived(c, paid)['spell_attack_bonus'] == 5
    with pytest.raises(HTTPException): bind_spell(c, spell, saved=bound[CAST_KEY])
    assert spell == original


@pytest.mark.parametrize('spell', ['Fire Bolt', 'Poison Spray'])
async def test_ready_release_keeps_original_racial_source_and_int_after_reload(client, db_session, created_knight,
        sample_session, sample_user, combat_server_dice, combat_turn_intent, spell):
    from tests.ready_trigger_helpers import post_with_ready_release
    c, h, _ = await elf(client, db_session, created_knight, spell)
    c.equipment = {}; combat = await _prepare_battle(db_session, c, sample_session, sample_user, False)
    target = Character(id=str(uuid4()), session_id=sample_session.id, user_id=c.user_id, is_player=False,
        name='Moving target', char_class='Fighter', race='Human', level=1, hp_current=100,
        ability_scores={**c.ability_scores, 'con': 10}, derived={'hp_max': 100, 'ac': 10, 'speed': 30},
        conditions=[], condition_durations={}, class_resources={}, equipment={})
    db_session.add(target)
    sample_session.game_state = {**sample_session.game_state, 'companion_ids': [target.id]}
    combat.turn_order = [combat.turn_order[0], {'character_id': target.id, 'name': target.name}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 20, 'y': 20}, target.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{sample_session.id}'
    ready = await client.post(url+'/ready-action', headers=h, json={'entity_id': c.id, 'action_type': 'spell',
        'target_id': target.id, 'trigger': 'target_moves', 'trigger_match': 'enters_reach',
        'spell_name': spell, 'spell_level': 0, 'expected_turn_token': f'1:0:{c.id}'})
    assert ready.status_code == 200, ready.text
    assert ready.json()['ready_action'][CAST_KEY]['source']['id'] == 'racial:high_elf'
    await db_session.refresh(c)
    c.ability_scores = {**c.ability_scores, 'int': 3}; c.class_resources = {}; await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=h, json=await combat_turn_intent(sample_session.id))
    assert ended.status_code == 200, ended.text
    combat_server_dice(d20=[8 if spell == 'Fire Bolt' else 12], damage=[3])
    req = {'entity_id': target.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{target.id}', 'request_id': str(uuid4())}
    done = await post_with_ready_release(client, url, '/move', headers=h, json=req)
    assert done.status_code == 200, done.text
    await db_session.refresh(target); await db_session.refresh(c)
    assert target.hp_current == 97, done.text  # INT 17 hits / DC13 fails; INT3 would miss / save.
    assert c.spell_slots == {}
    assert (await client.post(url+'/move', headers=h, json=req)).json() == done.json()


@pytest.mark.parametrize('cls', ['Wizard', 'Fighter'])
async def test_racial_mending_uses_materials_not_wizard_focus(client, db_session, player_cast, cls):
    from services.mending_source_service import resolve_source
    from services.spell_focus_service import available_focus_names
    from tests.integration.test_mending_executor import broken, world_tick
    s, c, h = player_cast
    c.race = 'Elf'; c.char_class = cls; c.cantrips = []; c.feats = []
    c.class_resources = {**(c.class_resources or {}), 'racial_cantrip': learn('Elf', 'Mending')}
    await db_session.commit()
    source = resolve_source(c)
    assert source.id == 'racial:high_elf' and source.ability == 'int'
    assert available_focus_names(c, {'spell_id': '5e_2014:spell:mending', 'focus_classes': ['Wizard']}, learning_source=source) == []
    state = await view(client, s, c, h)
    assert state['learning_source_options'][0]['id'] == 'racial:high_elf'
    req = body(c, state, spell_name='Mending', target={'item_id': 'key-1', 'break_id': 'split'},
        learning_source='racial:high_elf')
    started = await post(client, s, h, 'start', req)
    done = await finish(client, s, c, h, started)
    assert done['phase'] == 'completed'
    await db_session.refresh(c); await db_session.refresh(s)
    assert broken(c)[0]['repaired'] and world_tick(s) == 10
    assert (await post(client, s, h, 'start', req))['phase'] == 'completed'


async def test_class_and_feat_default_sources_are_explicit_and_use_their_own_ability(client, db_session, created_knight):
    c, _, _ = await elf(client, db_session, created_knight)
    c.char_class = 'Sorcerer'; c.ability_scores = {**c.ability_scores, 'cha': 20}
    from services.dnd_rules import calc_derived
    c.derived = calc_derived('Sorcerer', 1, c.ability_scores)
    spell = spell_service.get('火焰射线')
    c.cantrips = ['Fire Bolt']
    class_cast = bind_spell(c, spell, spell_name='Fire Bolt')
    assert class_cast[CAST_KEY]['source']['id'] == 'class:Sorcerer'
    assert class_cast[CAST_KEY]['spell_attack_bonus'] == 7
    c.cantrips = []; c.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Cleric',
        'cantrips': ['Mending', 'Light'], 'spell': 'Bless'}]
    c.ability_scores = {**c.ability_scores, 'wis': 14}
    c.derived = calc_derived('Sorcerer', 1, c.ability_scores)
    mending = bind_spell(c, spell_service.get('修复术'), spell_name='Mending')
    assert mending[CAST_KEY]['source']['id'] == 'magic_initiate:Cleric'
    assert mending[CAST_KEY]['spell_save_dc'] == 12


async def test_formal_ai_control_casts_racial_cantrip_once(client, db_session, created_knight,
        sample_session, sample_user, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from tests.integration.test_long_casting_handoff import control
    c, h, _ = await elf(client, db_session, created_knight)
    c.equipment = {}; combat = await _prepare_battle(db_session, c, sample_session, sample_user, False)
    await control(client, sample_session, c, h)
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火焰射线',
        'target_id': 'target', 'reason': 'racial cantrip', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[8], damage=[3])
    req = {'combat_id': combat.id, 'expected_turn_token': f'1:0:{c.id}'}
    url = f'/game/combat/{sample_session.id}/ai-turn'
    done = await client.post(url, headers=h, json=req)
    assert done.status_code == 200, done.text
    await db_session.refresh(sample_session); await db_session.refresh(c)
    assert sample_session.game_state['enemies'][0]['hp_current'] == 197, done.text
    assert c.spell_slots == {}
    assert (await client.post(url, headers=h, json=req)).status_code == 409
    await db_session.refresh(sample_session)
    assert sample_session.game_state['enemies'][0]['hp_current'] == 197
    assert decision.await_count == 1


@pytest.mark.parametrize('blocked', ['combat', 'revision', 'level', 'stranger'])
async def test_learning_checks_current_authority_and_state_before_writing(client, db_session, created_knight,
        sample_session, blocked):
    from api.auth import create_token
    from models import User
    c, h, _ = await elf(client, db_session, created_knight, None)
    c.session_id = sample_session.id; sample_session.player_character_id = c.id
    req = {'request_id': str(uuid4()), 'expected_level': 1, 'racial_cantrip': 'Fire Bolt',
        'expected_session_revision': sample_session.session_revision or 0}
    if blocked == 'combat': sample_session.combat_active = True
    if blocked == 'revision': req['expected_session_revision'] = 999
    if blocked == 'level': req['expected_level'] = 2
    if blocked == 'stranger':
        stranger = User(id=str(uuid4()), username='racial-stranger', password_hash='unused')
        db_session.add(stranger)
        h = {'Authorization': 'Bearer ' + create_token(stranger.id, stranger.username)}
    await db_session.commit()
    result = await client.post(f'/characters/{c.id}/racial-cantrip', headers=h, json=req)
    assert result.status_code == (403 if blocked == 'stranger' else 409), result.text
    await db_session.refresh(c)
    assert learned(c) is None and not c.level_up_receipts


async def test_racial_spell_meets_war_caster_learning_prerequisite_without_class_cantrips(client, db_session, created_knight):
    c, h, _ = await elf(client, db_session, created_knight, level=3, subclass='Champion')
    done = await client.post(f'/characters/{c.id}/level-up', headers=h, json={
        'request_id': str(uuid4()), 'expected_level': 3, 'feat_choice': {'name': 'War Caster'}})
    assert done.status_code == 200, done.text
    await db_session.refresh(c)
    assert c.level == 4 and c.cantrips == [] and learned(c)['name'] == '火焰射线'


async def test_formal_room_handoff_preserves_learning_receipt_and_pending_origin(client, db_session,
        created_knight, sample_session, sample_user, combat_server_dice):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    c, guest_headers, _ = await elf(client, db_session, created_knight, None)
    s = sample_session
    c.session_id = s.id; s.player_character_id = c.id
    host = User(id=str(uuid4()), username='racial-host', password_hash='unused')
    db_session.add(host); await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'RACIAL71'
    db_session.add_all([SessionMember(session_id=s.id, user_id=host.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers = {'Authorization': 'Bearer ' + create_token(host.id, host.username)}
    learning = {'request_id': str(uuid4()), 'expected_level': 1,
                'expected_session_revision': s.session_revision or 0, 'racial_cantrip': 'Fire Bolt'}
    learning_url = f'/characters/{c.id}/racial-cantrip'
    first = await client.post(learning_url, headers=guest_headers, json=learning)
    assert first.status_code == 200, first.text
    await db_session.refresh(c)
    c.equipment = {}
    combat = await _prepare_battle(db_session, c, s, sample_user, False)
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[3])
    url = f'/game/combat/{s.id}'
    pending = await client.post(url+'/spell-roll', headers=guest_headers, json={
        'request_id': str(uuid4()), 'combat_id': combat.id, 'caster_id': c.id,
        'expected_turn_token': f'1:0:{c.id}', 'spell_name': 'Fire Bolt', 'spell_level': 0, 'target_id': 'target'})
    assert pending.status_code == 200, pending.text
    assert (await client.post(f'/game/rooms/{s.id}/leave', headers=guest_headers)).status_code == 200
    claimed = await client.post(f'/game/rooms/{s.id}/claim-character', headers=host_headers, json={'character_id': c.id})
    assert claimed.status_code == 200, claimed.text
    assert (await client.post(learning_url, headers=guest_headers, json=learning)).status_code == 403
    assert (await client.post(learning_url, headers=host_headers, json=learning)).json() == first.json()
    confirm = {'pending_spell_id': pending.json()['pending_spell_id']}
    assert (await client.post(url+'/spell-confirm', headers=guest_headers, json=confirm)).status_code == 403
    done = await client.post(url+'/spell-confirm', headers=host_headers, json=confirm)
    assert done.status_code == 200, done.text
    assert done.json()['dice_detail']['attack_roll']['attack_total'] == 17
    assert (await client.post(url+'/spell-confirm', headers=host_headers, json=confirm)).json() == done.json()
    await db_session.refresh(c); await db_session.refresh(s)
    assert learned(c)['name'] == '火焰射线' and c.spell_slots == {} and c.cantrips == []
    assert s.game_state['enemies'][0]['hp_current'] == 197


async def test_racial_spell_does_not_enlarge_wizard_class_quota(client, db_session, created_knight):
    _, h, payload = await elf(client, db_session, created_knight)
    payload.update(char_class='Wizard', fighting_style=None, cantrips=['Fire Bolt', 'Mage Hand', 'Light'],
        known_spells=['Magic Missile', 'Shield', 'Mage Armor', 'Sleep', 'Detect Magic', 'Burning Hands'])
    valid = await client.post('/characters/create', headers=h, json=payload)
    assert valid.status_code == 200, valid.text
    assert len(valid.json()['cantrips']) == 3
    too_many = await client.post('/characters/create', headers=h, json={**payload,
        'cantrips': [*payload['cantrips'], 'Mending']})
    assert too_many.status_code == 400, too_many.text
