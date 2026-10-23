"""R0 audit reproducers: actual control mode must not discard Battle Master defense."""
import pytest

from services.character_control_service import set_character_control
from tests.integration.test_active_hit_confirmation import attack
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_human_battle_master_keeps_damage_choice(client, db_session, damage_battle, combat_server_dice):
    session, _, _, _, defender, _, _ = damage_battle
    set_character_control(session, defender, user_id=session.user_id)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[8])
    waiting, _ = await roll_damage(client, damage_battle)
    assert waiting['pending_damage']
    assert any(option['type'] == 'parry' for option in waiting['reaction_prompt']['options'])
    await db_session.refresh(defender)
    assert defender.hp_current == 30
    assert defender.class_resources['superiority_dice_remaining'] == 4


async def test_ai_battle_master_automatically_parries_active_attack_once(
        client, db_session, damage_battle, combat_server_dice):
    session, _, combat, headers, defender, _, _ = damage_battle
    set_character_control(session, defender, user_id=None)
    await db_session.commit()
    # Critical weapon dice produce enough incoming damage to trigger the
    # existing AI defense policy. This verifies payment and actual HP, not a flag.
    combat_server_dice(d20=[20], damage=[8])
    done, request = await roll_damage(client, damage_battle)
    assert not done.get('pending_damage')
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    assert defender.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[defender.id]['reaction_used']
    assert done['total_damage'] == max(0, done['raw_damage'] - 10) // 2
    assert defender.hp_current == 30 - done['total_damage']
    replay = await client.post(f'/game/combat/{session.id}/damage-roll', headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == done
    await db_session.refresh(defender)
    assert defender.class_resources['superiority_dice_remaining'] == 3


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ai_parry_and_damage_share_one_commit_and_receipt(client, db_session, damage_battle,
        combat_server_dice, monkeypatch, after_commit):
    from api.combat import attack_rolls
    session, _, combat, headers, defender, _, _ = damage_battle
    set_character_control(session, defender, user_id=None)
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[8])
    first = await attack(client, damage_battle)
    request = {'pending_attack_id': first['pending_attack_id']}
    original = attack_rolls.commit_revisioned

    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('AI parry commit fault')

    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    url = f'/game/combat/{session.id}/damage-roll'
    with pytest.raises(RuntimeError, match='AI parry commit fault'):
        await client.post(url, headers=headers, json=request)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', original)
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    assert defender.class_resources['superiority_dice_remaining'] == (3 if after_commit else 4)
    assert bool(combat.turn_states.get(defender.id, {}).get('reaction_used')) == after_commit
    if not after_commit:
        assert defender.hp_current == 30
    retried = await client.post(url, headers=headers, json=request)
    assert retried.status_code == 200, retried.text
    assert (await client.post(url, headers=headers, json=request)).json() == retried.json()
    await db_session.refresh(defender)
    assert defender.class_resources['superiority_dice_remaining'] == 3
    assert defender.hp_current == 30 - retried.json()['total_damage']
