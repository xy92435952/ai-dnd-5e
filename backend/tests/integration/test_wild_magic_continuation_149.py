"""Real HTTP parents under an explicit candidate spread policy, not final geometry acceptance."""
from copy import deepcopy

import pytest

from tests.integration.test_wild_magic_fireball_149 import (
    burning_battle, spell_battle, shield_battle,  # noqa: F401
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy, enemy, refresh

pytestmark = pytest.mark.integration


@pytest.fixture
async def explicit_wild_battle(db_session, burning_battle, monkeypatch):
    from services.dnd_rules import calc_derived
    from services import dnd_wild_magic, combat_fireball_target_service as fire
    session, caster, combat, headers, _, ward = burning_battle
    caster.char_class, caster.subclass = 'Sorcerer', 'Wild Magic'
    caster.ability_scores = {**caster.ability_scores, 'cha': 18}
    caster.derived = {**calc_derived('Sorcerer', caster.level, caster.ability_scores,
        subclass=caster.subclass), 'hp_max': 100, 'speed': 30}
    caster.known_spells, caster.prepared_spells = ['魔法飞弹'], []
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'1st': 3, '3rd': 1}
    caster.class_resources = {'tides_of_chaos_used': True}
    session.game_state = {**session.game_state, 'enemies': [enemy('target'), enemy('outside')]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'outside', 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5}, ward.id: {'x': 4, 'y': 8},
        'target': {'x': 6, 'y': 5}, 'outside': {'x': 13, 'y': 5}}
    await db_session.commit()

    # This open board has identical membership under both candidate policies.
    # The production default stays None until the user decides around corners.
    monkeypatch.setattr(fire, 'FIREBALL_SPREAD_RULE', 'radius_only')
    monkeypatch.setattr(dnd_wild_magic.random, 'randint', lambda low, high:
        {4: 2, 6: 3, 20: 10, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1: 3}[high])
    return session, caster, combat, headers, ward


@pytest.mark.parametrize('fault', [None, 'before_commit', 'after_commit'])
async def test_finished_parent_survives_child_save_and_transaction_retries(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch, fault):
    from services import dnd_wild_magic, combat_spell_save_decision_service as decisions
    session, caster, combat, headers, ward = explicit_wild_battle
    ward.char_class, ward.level = 'Fighter', 9
    ward.derived = {**ward.derived, 'proficiency_bonus': 4}
    ward.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    await refresh(db_session, session, caster, ward, combat)
    pending = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    assert pending['wild_magic_parent']['application']['result_damage'] == 9
    assert pending['wild_magic_parent']['pending']['spell_name'] == '魔法飞弹'
    assert pending['spell_name'] == '火球术' and pending['pending_spell_id'] == command['pending_spell_id']
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and not caster.class_resources['tides_of_chaos_used']
    assert combat.turn_states[caster.id]['action_used']
    assert caster.hp_current == ward.hp_current == 100
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert [call.args for call in rolls.call_args_list].count((1, 4)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 0
    count = rolls.call_count
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == waiting.json(), replay.text
    assert rolls.call_count == count

    assert 'wild_magic_parent' not in str(replay.json())
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    if fault is None:
        from services import combat_fireball_target_service as fire
        monkeypatch.setattr(fire, 'FIREBALL_SPREAD_RULE', None)
        caster.derived = {**caster.derived, 'spell_save_dc': 99}
        caster.ability_scores = {**caster.ability_scores, 'cha': 30}
        await db_session.commit()
    original_commit = decisions.commit_revisioned
    if fault:
        async def fail_commit(db, current_session, **kwargs):
            if fault == 'after_commit':
                await original_commit(db, current_session, **kwargs)
            raise RuntimeError('wild-child-transaction')
        monkeypatch.setattr(decisions, 'commit_revisioned', fail_commit)
        with pytest.raises(RuntimeError, match='wild-child-transaction'):
            await client.post(url+'/reaction', headers=headers, json=answer)
        monkeypatch.setattr(decisions, 'commit_revisioned', original_commit)
        await refresh(db_session, session, caster, ward, combat)
        assert caster.spell_slots == {'1st': 2, '3rd': 1}
        if fault == 'before_commit':
            assert combat.turn_states[caster.id]['pending_spell'] == pending
            assert caster.hp_current == ward.hp_current == 100
            assert session.game_state['enemies'][0]['hp_current'] == 91
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    await refresh(db_session, session, caster, ward, combat)
    assert (caster.hp_current, ward.hp_current) == (76, 76)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {'target': 67, 'outside': 100}
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert not caster.class_resources['tides_of_chaos_used']
    final_parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final_parent.status_code == 200 and not final_parent.json().get('pending_save'), final_parent.text
    assert final_parent.json()['dice_detail']['wild_magic_fireball']['damage'] == 72
    assert 'wild_magic_parent' not in str(final_parent.json())
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 4)) == 1
    assert calls.count((0, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1)) == 1
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, caster.hp_current, ward.hp_current))
    count = rolls.call_count
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == final_parent.json()
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, caster.hp_current, ward.hp_current)
    assert rolls.call_count == count


async def test_closed_fireball_policy_preserves_existing_parent_and_old_surge_receipt(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch):
    from services import combat_fireball_target_service as fire
    session, caster, combat, headers, ward = explicit_wild_battle
    monkeypatch.setattr(fire, 'FIREBALL_SPREAD_RULE', None)
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    finished = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert finished.status_code == 200 and finished.json()['damage'] == 9, finished.text
    assert '火球术' in finished.json()['wild_magic_surge']['effect']
    assert 'fireball_result' not in finished.json()['wild_magic_surge']
    await refresh(db_session, session, caster, ward, combat)
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and not caster.class_resources['tides_of_chaos_used']
    assert caster.hp_current == ward.hp_current == 100
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {'target': 91, 'outside': 100}
    assert combat.turn_states[caster.id]['action_used'] and not combat.turn_states[caster.id].get('pending_spell')
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 0
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    count = rolls.call_count
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == finished.json(), replay.text
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert rolls.call_count == count


async def test_child_rejects_changed_finished_parent_without_clearing_it(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch):
    session, caster, combat, headers, ward = explicit_wild_battle
    ward.char_class, ward.level = 'Fighter', 9
    ward.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    await db_session.refresh(combat)
    original = deepcopy(combat.turn_states)
    changed = deepcopy(original)
    changed[caster.id]['pending_spell']['wild_magic_parent']['application']['result_damage'] = 900
    combat.turn_states = changed
    await db_session.commit()
    count = rolls.call_count
    rejected = await client.post(url+'/reaction', headers=headers, json=answer)
    assert rejected.status_code == 409, rejected.text
    await refresh(db_session, session, caster, ward, combat)
    assert combat.turn_states == changed
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 91 and ward.hp_current == 100
    assert rolls.call_count == count
    combat.turn_states = original
    await db_session.commit()
    restored = await client.post(url+'/reaction', headers=headers, json=answer)
    assert restored.status_code == 200 and restored.json()['damage'] == 9, restored.text


async def test_child_absorb_reaction_updates_both_original_receipts_without_new_parent_dice(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch):
    from services import dnd_wild_magic
    session, caster, combat, headers, ward = explicit_wild_battle
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 2}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 91
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'absorb_elements',
        'pending_reaction_id': prompt['pending_reaction_id']}
    finished = await client.post(url+'/reaction', headers=headers, json=answer)
    assert finished.status_code == 200 and not finished.json()['pending_save'], finished.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == 76 and ward.hp_current == 88
    assert session.game_state['enemies'][0]['hp_current'] == 67
    assert caster.spell_slots == {'1st': 2, '3rd': 1} and ward.spell_slots == {'1st': 1}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 4)) == 1 and calls.count((1, 6)) == 8
    assert calls.count((0, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1)) == 1
    count = rolls.call_count
    parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    assert parent.json()['wild_magic_surge']['fireball_result']['damage'] == 60
    assert parent.json()['damage'] == 9 and parent.json()['target_new_hp'] == 67
    assert parent.json()['target_state']['new_hp'] == 67
    assert parent.json()['target_results'][0]['new_hp'] == 67
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == finished.json()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == parent.json()
    assert rolls.call_count == count


async def test_missing_child_material_preserves_parent_damage_cost_and_surge_receipt(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch):
    session, caster, combat, headers, ward = explicit_wild_battle
    caster.equipment = {}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['damage'] == 9, result.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 100
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert not caster.class_resources['tides_of_chaos_used']
    child = result.json()['wild_magic_surge']['fireball_result']
    assert child['status'] == 'not_cast' and child['reason'] == 'components_unavailable'
    assert '材料' in child['detail'] and child['damage'] == 0
    assert combat.turn_states[caster.id]['action_used'] and not combat.turn_states[caster.id].get('pending_spell')
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 0
    count = rolls.call_count
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    await refresh(db_session, session, caster, ward, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert rolls.call_count == count
