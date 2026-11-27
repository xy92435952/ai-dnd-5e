"""Nonray Ready damage remains unpaid while a saved mitigation is chosen."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_absorb_reuses_original_hit_and_damage_without_recasting(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, kind):
    from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=kind)
    await db_session.refresh(ward)
    ward.known_spells = ['Absorb Elements']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    assert first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt and prompt['resolution_stage'] == 'before_damage', first.text
    assert [p['type'] for p in prompt['options']] == ['absorb_elements']
    for obj in (ward, caster, combat, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 100
    context = combat.turn_states[source]['pending_ready_spell_hit']['context']
    pending = context.get('pending') or context
    checkpoint = 'single_damage' if kind == 'character' else 'ready_damage'
    rolled = deepcopy(pending[checkpoint])
    assert rolled['raw_damage'] == 6
    slots = deepcopy(caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots'])
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = choice(ward, combat, prompt, 'absorb_elements')
    a, b = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    done = a.json()
    assert not done['pending_movement'] and not done['pending_defense']
    for obj in (ward, caster, session, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 97 and ward.spell_slots['1st'] == 2
    assert combat.turn_states[ward.id]['reaction_used']
    assert (caster.spell_slots if kind == 'character' else session.game_state['enemies'][0]['spell_slots']) == slots
    result = done['movement_result']['ready_action_results'][0]
    assert result['damage'] == 3 and result['dice_detail']['base_roll'] == rolled['dice_detail']['base_roll']
    assert (await client.post(url+'/move', headers=headers, json=move)).json() == done['movement_result']


async def replace_ready(db, fixture, source, name, level):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.dnd_rules import calc_derived
    session, caster, combat, _, _, ward = fixture
    for obj in (session, caster, combat):
        await db.refresh(obj)
    ready = build_ready_spell_payload(actor_id=source, actor_name='Prepared mage', target_id=ward.id,
        target_name=ward.name, spell_name=name, spell_level=level, slot_already_consumed=bool(level),
        slot_key='4th' if level == 4 else '1st', slots_remaining=1)
    ready['character_level'] = 9
    combat.turn_states = {**combat.turn_states, source: {**combat.turn_states[source], 'ready_action': ready}}
    if source == caster.id:
        caster.char_class, caster.subclass, caster.level = 'Cleric', None, 9
        caster.known_spells = [name]
        caster.derived = {**calc_derived('Cleric', 9, caster.ability_scores), 'spell_save_dc': 15}
        caster.concentration = ready['concentration_spell_name']
        caster.spell_slots = {'1st': 1, '4th': 1}
    else:
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'known_spells': [name], 'spell_slots': {'1st': 1, '4th': 1},
            'concentration': ready['concentration_spell_name']}]}
    await db.commit()


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('defense', ['uncanny_dodge', 'cutting_words_damage', 'parry'])
async def test_ready_damage_reductions_precede_resistance(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, defense):
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=kind)
    if defense == 'parry':
        await replace_ready(db_session, shield_battle, source, '灵能之触', 1)
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 5}, source: {'x': 5, 'y': 5}}
        move.update(to_x=5, to_y=6)
    await db_session.refresh(ward)
    cls, sub = {'uncanny_dodge': ('Rogue', 'Thief'), 'cutting_words_damage': ('Bard', 'Lore'),
        'parry': ('Fighter', 'Battle Master')}[defense]
    ward.char_class, ward.subclass, ward.level = cls, sub, 10
    ward.known_spells = []
    ward.derived = {**calc_derived(cls, 10, ward.ability_scores, sub), 'hp_max': 100, 'ac': 15,
        'resistances': ['necrotic' if defense == 'parry' else 'fire']}
    ward.class_resources = {'bardic_inspiration_remaining': 3, 'superiority_dice_remaining': 3,
        'maneuvers_known': ['parry']}
    from services.character_control_service import set_character_control
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt and prompt['resolution_stage'] == 'before_damage', first.text
    assert [p['type'] for p in prompt['options']] == [defense]
    combat_server_dice(damage=[2])
    answer = choice(ward, combat, prompt, defense)
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    # Fire Bolt 6: dodge -> 3 -> resistance 1; words -> 4 -> resistance 2.
    # Inflict Wounds 9: parry 2 + DEX 2 -> 5 -> resistance 2.
    expected = 1 if defense == 'uncanny_dodge' else 2
    assert ward.hp_current == 100-expected
    assert done.json()['movement_result']['ready_action_results'][0]['damage'] == expected
    if defense != 'uncanny_dodge':
        resource = 'bardic_inspiration_remaining' if defense == 'cutting_words_damage' else 'superiority_dice_remaining'
        assert ward.class_resources[resource] == 2


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_save_damage_words_reduce_the_roll_before_halving(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=kind)
    await replace_ready(db_session, shield_battle, source, '枯萎', 4)
    await db_session.refresh(ward)
    ward.char_class, ward.subclass, ward.level = 'Bard', 'Lore', 10
    ward.known_spells = []
    ward.derived = {**calc_derived('Bard', 10, ward.ability_scores, 'Lore'), 'hp_max': 100, 'ac': 15,
        'resistances': ['necrotic']}
    ward.class_resources = {'bardic_inspiration_remaining': 3}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['resolution_stage'] == 'before_damage' and not prompt['is_attack']
    assert [p['type'] for p in prompt['options']] == ['cutting_words_damage']
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    done = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, prompt, 'cutting_words_damage'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 95 and ward.class_resources['bardic_inspiration_remaining'] == 2
    result = done.json()['movement_result']['ready_action_results'][0]
    assert result['damage'] == 5 and result['dice_detail']['base_roll']['total'] == 24
    effect = result['dice_detail']['damage_reaction']
    assert effect['damage_roll_before'] == 24 and effect['damage_roll_after'] == 21


async def stage(client, db, fixture, intent, dice, *, kind='character', shield=False):
    session, caster, combat, headers, _, ward = fixture
    url, move, source = await prepare(client, db, fixture, intent, caster_kind=kind)
    await db.refresh(ward)
    ward.known_spells = ['Absorb Elements', *(['Shield'] if shield else [])]
    await db.commit()
    dice(d20=[15], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    return url, move, source, first.json()['reaction_prompt']


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('absent', ['source', 'target'])
@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
async def test_absent_ready_damage_preserves_roll_but_cancels_cost_and_hp(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, absent, status):
    from tests.integration.test_banishment_defense_recovery import mark_absent
    from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await stage(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind)
    await db_session.refresh(combat)
    context = combat.turn_states[source]['pending_ready_spell_hit']['context']
    pending = context.get('pending') or context
    checkpoint = 'single_damage' if kind == 'character' else 'ready_damage'
    rolled = deepcopy(pending[checkpoint]['dice_detail'])
    await mark_absent(db_session, session, combat, ward if absent == 'target' else caster if kind == 'character' else 'enemy', status)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(url, headers=headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert p['cancellation_reason'] == 'participant_absent' and not p['options']
    done = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, prompt, 'absorb_elements'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 3
    result = done.json()['movement_result']['ready_action_results'][0]
    assert result['damage'] == 0 and result['dice_detail']['cancelled']
    assert result['dice_detail']['base_roll'] == rolled['base_roll']


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ready_mitigation_commit_fault_keeps_original_payment(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, after_commit):
    from services import state_revision_service as boundary
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await stage(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind)
    for obj in (ward, caster, combat, session):
        await db_session.refresh(obj)
    before = (ward.hp_current, deepcopy(ward.spell_slots), deepcopy(combat.turn_states), deepcopy(session.game_state))
    answer = choice(ward, combat, prompt, 'absorb_elements')
    commit = boundary.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(boundary.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('Ready mitigation commit fault')
    monkeypatch.setattr(boundary, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='Ready mitigation commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(boundary, 'commit_revisioned', commit)
    for obj in (ward, combat, session):
        await db_session.refresh(obj)
    if not after_commit:
        assert (ward.hp_current, ward.spell_slots, combat.turn_states, session.game_state) == before
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 97 and ward.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_initial_save_mitigation_concentration_and_return_share_receipts(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from tests.integration.test_banishment_return_ready_damage import setup
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent, kind=kind)
    await replace_ready(db_session, shield_battle, source, '酸液飞溅', 0)
    await db_session.refresh(ward)
    ward.known_spells = ['Absorb Elements']
    if kind == 'character':
        caster.char_class = 'Wizard'
        caster.cantrips = ['Acid Splash']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    initial = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    defense = await client.post(url+'/reaction', headers=headers, json=initial)
    assert defense.status_code == 200 and defense.json()['pending_defense'], defense.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    mitigate = choice(ward, combat, defense.json()['reaction_prompt'], 'absorb_elements')
    concentration = await client.post(url+'/reaction', headers=headers, json=mitigate)
    assert concentration.status_code == 200 and concentration.json()['pending_concentration'], concentration.text
    await db_session.refresh(ward)
    assert ward.hp_current == 97
    check = choice(ward, combat, concentration.json()['reaction_prompt'], 'decline')
    arrival = await client.post(url+'/reaction', headers=headers, json=check)
    assert arrival.status_code == 200 and arrival.json()['reaction_prompt']['reactor_character_id'] == passenger.id, arrival.text
    done = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, arrival.json()['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for request in (initial, mitigate, check):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('pending_defense'), replay.text
        assert not replay.json().get('pending_save') and not replay.json().get('pending_movement')
    for obj in (ward, passenger):
        await db_session.refresh(obj)
    assert ward.hp_current == 97 and ward.spell_slots['1st'] == 2 and passenger.hp_current == 57


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_shield_decline_then_absorb_updates_early_receipt(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await stage(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind, shield=True)
    assert prompt['resolution_stage'] == 'before_hit_confirmation'
    shield = choice(ward, combat, prompt, 'decline')
    damage = await client.post(url+'/reaction', headers=headers, json=shield)
    assert damage.status_code == 200, damage.text
    p = damage.json()['reaction_prompt']
    assert p['resolution_stage'] == 'before_damage'
    done = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, p, 'absorb_elements'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    old = await client.post(url+'/reaction', headers=headers, json=shield)
    assert old.status_code == 200 and old.json()['damage'] == 3, old.text
    assert not old.json()['pending_defense'] and not old.json()['pending_movement']
    assert old.json()['target_new_hp'] == 97


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ai_defender_parries_ready_melee_spell_without_a_human_wait(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from services.character_control_service import set_character_control
    from services.dnd_rules import calc_derived
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=kind)
    await replace_ready(db_session, shield_battle, source, '灵能之触', 1)
    await db_session.refresh(ward)
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Battle Master', 10
    ward.known_spells = []
    ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, 'Battle Master'), 'hp_max': 100, 'ac': 15}
    ward.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['parry']}
    set_character_control(session, ward, user_id=None)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 5}, source: {'x': 5, 'y': 5}}
    move.update(to_x=5, to_y=6)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 96 and ward.class_resources['superiority_dice_remaining'] == 2
    assert done.json()['ready_action_results'][0]['dice_detail']['damage_reaction']['type'] == 'parry'
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id]['reaction_used']
    for state in combat.turn_states.values():
        assert not state.get('pending_attack_reaction') and not state.get('pending_ready_spell_hit')
    assert (await client.post(url+'/move', headers=headers, json=move)).json() == done.json()


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_defense_follows_controller_and_private_ws_projection(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await stage(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind)
    for obj in (session, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ready-defense-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    mine = (await client.get(url, headers=guest_headers)).json()
    old = (await client.get(url, headers=headers)).json()
    assert mine['turn_states'][ward.id]['pending_attack_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert not old['turn_states'][ward.id].get('pending_attack_reaction')
    answer = choice(ward, combat, prompt, 'absorb_elements')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    done = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert {call.args[1] for call in sent.await_args_list} == {caster.user_id, guest.id}
    for packet in packets:
        assert packet['combat_revision'] == done.json()['combat_revision']
        assert packet['combat']['entities'][ward.id]['hp_current'] == 97
    for data in [mine, old, done.json(), *packets]:
        for private in ('pending_ready_spell_hit', 'ready_damage', 'raw_components', 'resolved_saves'):
            assert private not in str(data)
