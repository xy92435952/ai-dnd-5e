"""A paid mapped fall opens the original Laughter save exactly once."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authored_module_import import upload_env  # noqa: F401
from tests.integration.test_combat_feather_fall_169 import authored_combat_drop, public_only  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_damage_save_choices import BARDIC, INDOMITABLE
from tests.integration.test_laughter_displacement_hazard_choices import cast_laughter
from tests.integration.test_laughter_single_spell_damage_choices import view
from tests.integration.test_pushing_feather_fall_171 import authored_push_drop  # noqa: F401
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, start_reaction_move  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration


async def laughed(client, db, session, combat, hero, target, host, queues, monkeypatch, position):
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))

    def spell_dice(*, d20):
        queues[20].extendleft(reversed(d20))

    await db.refresh(session)
    caster = await cast_laughter(client, db, session, combat, hero, target, host, spell_dice, position=position)
    await db.commit()
    return caster


def inspire(character, caster):
    character.class_resources = {**character.class_resources,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': caster.id}}


async def choice(client, session, combat, owner, character, kind, key):
    board = await view(client, session, owner)
    public_only(board)
    prompt = board['turn_states'][character.id][key]
    return {'character_id': character.id, 'target_id': prompt.get('target_id') or character.id, 'combat_id': combat.id,
        'reaction_type': kind, 'pending_reaction_id': prompt['pending_reaction_id']}, prompt


async def check_landing(db, combat, actor, position, hp):
    await db.refresh(combat)
    await db.refresh(actor)
    assert combat.entity_positions[actor.id] == position
    assert actor.hp_current == hp and 'prone' in actor.conditions


async def test_walk_into_drop_retains_paid_landing_after_laughter_choice(
        client, db_session, authored_combat_drop, monkeypatch):
    session, actor, combat, host, queues, rolls = authored_combat_drop
    caster = await laughed(client, db_session, session, combat, actor, actor, host, queues,
        monkeypatch, {'x': 1, 'y': 3, 'z': 20})
    inspire(actor, caster)
    await db_session.commit()
    queues[20].extend([12, 8])
    queues[6].append(4)
    before = list(rolls)
    move = {**turn(combat), 'entity_id': actor.id, 'to_x': 3, 'to_y': 1, 'request_id': str(uuid4())}
    started = await post(client, session, host, 'move', move)
    assert started['pending_after_damage'] and started['pending_movement'] and started['pending_save']
    landing = {'x': 2, 'y': 1, 'z': 0}
    await check_landing(db_session, combat, actor, landing, 23)
    assert get_turn_state(combat, actor.id)['movement_used'] == 2
    request, prompt = await choice(client, session, combat, host, actor, 'bardic_spell_save', BARDIC)
    assert prompt['applied_damage'] == 7
    resolved = await post(client, session, host, 'reaction', request)
    assert not resolved['pending_movement'] and not resolved.get('pending_after_damage')
    root = await post(client, session, host, 'move', move)
    assert root == await post(client, session, host, 'move', move)
    assert root['positions'][actor.id] == landing
    hazard = root['hazard_result']
    assert hazard['trigger'] == 'fall_damage' and hazard['final_damage'] == 7
    assert hazard['condition_damage_save']['ended']
    assert resolved == await post(client, session, host, 'reaction', request)
    await check_landing(db_session, combat, actor, landing, 23)
    assert 'incapacitated' not in actor.conditions
    assert get_turn_state(combat, actor.id)['movement_used'] == 2
    assert rolls == before + [(6, 3), (6, 4), (20, 12), (20, 8), (6, 4)]
    assert not any(queues.values())


@pytest.mark.parametrize('authored_push_drop', ['decline'], indirect=True)
async def test_weapon_push_landing_opens_separate_wisdom_choice(
        client, db_session, authored_push_drop, monkeypatch):
    _, session, combat, hero, ward, host, guest, queues, rolls, _ = authored_push_drop
    caster = await laughed(client, db_session, session, combat, hero, ward, host, queues,
        monkeypatch, {'x': 3, 'y': 6, 'z': 20})
    queues[20].clear()
    queues[20].extend([19, 18, 1, 6, 4, 12, 8])  # Prone attack, Strength, then two Wisdom pairs.
    queues[6].append(4)
    attack = await post(client, session, host, 'attack-roll', {**turn(combat), 'entity_id': hero.id,
        'target_id': ward.id, 'request_id': str(uuid4())})
    selected = await post(client, session, host, 'reaction', {'character_id': hero.id, 'combat_id': combat.id,
        'reaction_type': 'pushing_attack', 'target_id': ward.id, 'maneuver_distance_ft': 5,
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id']})
    assert not selected['pending_save']
    await db_session.refresh(ward)
    inspire(ward, caster)
    await db_session.commit()
    damage = {'pending_attack_id': attack['pending_attack_id']}
    opening = await post(client, session, host, 'damage-roll', damage)
    assert opening['pending_after_damage'] and opening['total_damage'] == 11
    await check_landing(db_session, combat, ward, {'x': 5, 'y': 6, 'z': 20}, 19)
    decline, hit_save = await choice(client, session, combat, guest, ward, 'decline', BARDIC)
    assert hit_save['applied_damage'] == 11
    before = list(rolls)
    impact = await post(client, session, guest, 'reaction', decline)
    assert impact['pending_after_damage'] and impact['pending_pushing']
    await check_landing(db_session, combat, ward, {'x': 5, 'y': 7, 'z': 0}, 12)
    request, prompt = await choice(client, session, combat, guest, ward, 'bardic_spell_save', BARDIC)
    assert prompt['applied_damage'] == 7 and BARDIC not in (await view(client, session, host))['turn_states'][ward.id]
    await post(client, session, host, 'reaction', request, status=403)
    answered = await post(client, session, guest, 'reaction', request)
    assert not answered['pending_pushing'] and not answered['pending_after_damage']
    root = await post(client, session, host, 'damage-roll', damage)
    assert root['damage_roll'] == opening['damage_roll'] and root['total_damage'] == 11
    hazard, = root['maneuver_effect']['hazards']
    assert hazard['final_damage'] == 7 and hazard['condition_damage_save']['ended']
    assert not (await post(client, session, guest, 'reaction', decline))['pending_pushing']
    assert answered == await post(client, session, guest, 'reaction', request)
    await db_session.refresh(caster)
    await db_session.refresh(hero)
    assert caster.spell_slots == {'1st': 0} and hero.class_resources['superiority_dice_remaining'] == 2
    assert rolls == before + [(6, 3), (6, 4), (20, 12), (20, 8), (6, 4)]
    assert not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_decline'], indirect=True)
@pytest.mark.parametrize('feather', ['decline', 'indomitable', 'protect'])
async def test_dragged_passenger_lands_or_descends_without_repaying_reaction(
        client, db_session, authored_reaction_drop, monkeypatch, feather):
    _, session, combat, hero, carrier, feather_caster, passenger, host, guest, queues, rolls = authored_reaction_drop
    caster = await laughed(client, db_session, session, combat, hero, passenger, host, queues,
        monkeypatch, {'x': 2, 'y': 8, 'z': 20})
    inspire(passenger, caster)
    if feather == 'indomitable':
        passenger.level = 9
        passenger.class_resources = {**passenger.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    if feather == 'protect':
        queues[6].pop()
        queues[6].pop()
    else:
        queues[20].extend([6, 4, 19] if feather == 'indomitable' else [12, 8])
        queues[6].append(4)
    _, _, damage, _, move, pending = await start_reaction_move(client, authored_reaction_drop)
    assert pending['pending_movement']
    request, prompt = await choice(client, session, combat, host, feather_caster,
        'feather_fall' if feather == 'protect' else 'decline', 'pending_attack_reaction')
    assert prompt['trigger'] == 'fall_damage' and request['target_id'] == passenger.id
    before = list(rolls)
    landing = await post(client, session, host, 'reaction', request)
    if feather != 'protect':
        assert landing['pending_movement'] and landing['pending_after_damage']
        await check_landing(db_session, combat, passenger, {'x': 4, 'y': 7, 'z': 0}, 23)
        save, prompt = await choice(client, session, combat, host, passenger, 'bardic_spell_save', BARDIC)
        assert prompt['applied_damage'] == 7
        await post(client, session, guest, 'reaction', save, status=403)
        await post(client, session, host, 'reaction', {**save, 'target_id': carrier.id}, status=409)
        if feather == 'indomitable':
            wait = await post(client, session, host, 'reaction', save)
            assert wait['pending_after_damage'] and wait['pending_movement']
            save, prompt = await choice(client, session, combat, host, passenger, 'indomitable', INDOMITABLE)
            assert prompt['save_result']['ability'] == 'wis'
        commit = AsyncSession.commit

        async def lost_response(db):
            await commit(db)
            raise RuntimeError('landing response lost')

        with monkeypatch.context() as fault:
            fault.setattr(AsyncSession, 'commit', lost_response)
            with pytest.raises(RuntimeError, match='landing response lost'):
                await post(client, session, host, 'reaction', save)
        resolved = await post(client, session, host, 'reaction', save)
        assert not resolved['pending_movement'] and not resolved['pending_after_damage']
        assert resolved['reaction_effect']['hazard']['condition_damage_save']['ended']
        assert (await post(client, session, host, 'reaction', request))['reaction_effect']['hazard']['condition_damage_save']['ended']
        wisdom = [(20, 6), (20, 4), (6, 4), (20, 19)] if feather == 'indomitable' else [(20, 12), (20, 8), (6, 4)]
        assert rolls == before + [(6, 3), (6, 4), *wisdom]
    else:
        assert not landing.get('pending_after_damage')
        assert rolls == before
        assert BARDIC not in (await view(client, session, host))['turn_states'].get(passenger.id, {})
    root = await post(client, session, guest, 'reaction', move)
    assert not root['pending_movement'] and not root.get('pending_after_damage')
    assert root == await post(client, session, guest, 'reaction', move)
    assert not (await post(client, session, host, 'damage-roll', damage))['pending_movement']
    await db_session.refresh(combat)
    await db_session.refresh(passenger)
    await db_session.refresh(feather_caster)
    assert get_turn_state(combat, carrier.id)['reaction_used']
    assert not get_turn_state(combat, passenger.id).get('reaction_used')
    assert passenger.hp_current == (30 if feather == 'protect' else 23)
    assert feather_caster.spell_slots == {'1st': 1 if feather == 'protect' else 2}
    assert ('incapacitated' in passenger.conditions) is (feather == 'protect')
    assert not any(queues.values())
