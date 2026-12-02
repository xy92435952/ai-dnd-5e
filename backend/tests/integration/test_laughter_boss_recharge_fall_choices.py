"""A shared authored fall preserves the paid boss action or recharge during a Laughter save."""
import pytest

from tests.integration import test_boss_feather_fall_179 as boss
from tests.integration import test_boss_simultaneous_feather_fall_243 as boss_group
from tests.integration import test_recharge_feather_fall_178 as recharge
from tests.integration import test_recharge_simultaneous_feather_fall_244 as recharge_group
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_boss_feather_fall_179 import native_boss  # noqa: F401
from tests.integration.test_laughter_fall_damage_choices import BARDIC, INDOMITABLE, inspire, laughed
from tests.integration.test_recharge_feather_fall_178 import native_recharge  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('native_boss', ['two-falls', 'lair-cast'], indirect=True)
async def test_boss_fall_preserves_paid_action_for_laughter_save(client, db_session, native_boss, monkeypatch):
    b = native_boss
    point, drop = await boss_group.prepare_peer_drop(db_session, b)
    b.queues[6].clear()
    b.queues[6].extend([6, 6, 3, 4])
    caster = await laughed(client, db_session, b.session, b.combat, b.ward, b.peer, b.host, b.queues,
        monkeypatch, {**point, 'y': point['y'] + 1})
    b.queues[20].extend([5, 3, 12, 8])
    endpoint, root, feather, start = await boss_group.open_action(client, db_session, b,
        prefall_checks=[(20, 5), (20, 3)])
    await resolve_peer_save(client, db_session, b, boss, caster, endpoint, root, feather, drop)
    assert b.rolls[start:] == [*boss_group.ACTION_DICE, (20, 5), (20, 3),
        *boss_group.DROP_DICE, (20, 12), (20, 8), (6, 4)]
    assert not any(b.queues.values())


@pytest.mark.parametrize('native_recharge', ['two-falls'], indirect=True)
async def test_recharge_fall_preserves_paid_turn_for_laughter_save(client, db_session, native_recharge, monkeypatch):
    b = native_recharge
    point, drop = await recharge_group._prepare_peer(db_session, b, fall_damage=[3, 4])
    caster = await laughed(client, db_session, b.session, b.combat, b.ward, b.peer, b.host, b.queues,
        monkeypatch, {**point, 'y': point['y'] + 2})
    b.queues[20].extend([5, 3, 12, 8])
    root, feather, start = await recharge_group._open(client, db_session, b)
    b.queues[20].append(19)
    b.peer.level = 9
    b.peer.class_resources = {**b.peer.class_resources, 'indomitable_remaining': 1}
    await resolve_peer_save(client, db_session, b, recharge, caster, '/ai-turn', root, feather, drop, reroll=True)
    assert b.rolls[start:] == [*recharge_group.DAMAGE_DICE, *recharge_group.SAVE_DICE,
        (20, 5), (20, 3), *recharge_group.FALL_DICE, (20, 12), (20, 8), (6, 1), (20, 19)]
    assert b.decision.await_count == 1 and not any(b.queues.values())


async def resolve_peer_save(client, db, b, helper, caster, endpoint, root, feather, drop, *, reroll=False):
    assert 'incapacitated' in b.peer.conditions
    inspire(b.peer, caster)
    b.queues[6].append(1 if reroll else 4)
    await db.commit()
    cast = helper.reaction(b, b.rescuer, feather, 'feather_fall', target_id=b.ward.id,
        feather_fall_target_ids=[b.ward.id])
    response = await helper.post(client, b, 'protect-first-only', '/reaction', b.guest, cast)
    await helper.state(db, b)
    assert response['pending_after_damage'] and response['pending_save'] and not response['pending_concentration']
    assert not response['pending_damage'] and not response['pending_defense'] and response['reaction_prompt'] is None
    assert b.ward.hp_current == 88 and b.peer.hp_current == 81
    assert b.rescuer.spell_slots == {'1st': 1}

    observer = await helper.get(client, b, 'save-hidden-from-feather-caster', b.guest)
    assert BARDIC not in observer['turn_states'].get(b.peer.id, {})
    owner = await helper.get(client, b, 'victim-choice', b.host)
    pending = owner['turn_states'][b.peer.id][BARDIC]
    assert pending['trigger'] == 'spell_save' and pending['applied_damage'] == 7
    assert 'continuation' not in pending
    use = helper.reaction(b, b.peer, pending, 'bardic_spell_save', target_id=b.peer.id)
    paused = await helper.state(db, b)
    original = await helper.replay(client, b, 'same-original-during-control-save', endpoint, b.host, root)
    assert original['pending_after_damage'] and not original['pending_concentration']
    assert original['reaction_prompt']['pending_reaction_id'] == pending['pending_reaction_id']
    assert 'continuation' not in original['reaction_prompt']
    await helper.post(client, b, 'wrong-owner-cannot-spend', '/reaction', b.guest, use, 403)
    await helper.post(client, b, 'wrong-target-cannot-spend', '/reaction', b.host,
        {**use, 'target_id': b.ward.id}, 409)
    assert await helper.state(db, b) == paused

    resolved = await helper.post(client, b, 'use-inspiration-on-landing', '/reaction', b.host, use)
    if reroll:
        assert resolved['pending_after_damage'] and not resolved['pending_concentration']
        replacement = resolved['reaction_prompt']
        assert replacement['save_result']['ability'] == 'wis' and 'continuation' not in replacement
        assert replacement['pending_reaction_id'] != pending['pending_reaction_id']
        pending_receipt = await helper.replay(client, b, 'original-during-indomitable', endpoint, b.host, root)
        assert pending_receipt['reaction_prompt'] == replacement
        use = helper.reaction(b, b.peer, replacement, 'indomitable', target_id=b.peer.id)
        resolved = await helper.post(client, b, 'use-indomitable-on-landing', '/reaction', b.host, use)
        assert resolved['dice_roll']['label'] == '不屈：受伤豁免'
    assert resolved['reaction_effect']['type'] == 'condition_damage_save_choice'
    assert resolved['reaction_effect']['save']['ability'] == 'wis'
    assert resolved['reaction_effect']['hazard']['condition_damage_save']['ended']
    finished = await helper.state(db, b)
    final = await helper.replay(client, b, 'original-terminal', endpoint, b.host, root)
    assert not final.get('pending_after_damage') and not final.get('pending_save') and not final['reaction_prompt']
    ward, peer = final['target_results']
    assert ward['target_id'] == b.ward.id and ward['forced_movement']['fall']['protected']
    assert peer['target_id'] == b.peer.id
    hazard = peer['forced_movement']['fall']
    assert hazard['damage_roll']['rolls'] == [3, 4] and hazard['condition_damage_save']['ended']
    assert b.combat.entity_positions[b.peer.id] == {**drop, 'z': 0}
    assert b.peer.hp_current == 81 and 'prone' in b.peer.conditions and 'incapacitated' not in b.peer.conditions
    assert b.peer.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert b.peer.class_resources['indomitable_remaining'] == 0
    assert await helper.replay(client, b, 'exact-save-receipt', '/reaction', b.host, use) == resolved
    paid = await helper.replay(client, b, 'feather-fall-followed-receipt', '/reaction', b.guest, cast)
    assert not paid.get('pending_after_damage') and not paid['reaction_prompt']
    assert await helper.state(db, b) == finished
