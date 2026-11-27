"""Compatibility casting preserves the same paid area hazard continuation."""
import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_enemy_forced_hazard_absorb_239 import prepare_enemy, terminal_forced_move
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import guest_prompt
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode,observe_original', [('decline', False), ('counter', False), ('counter', True)])
async def test_direct_thunderwave_pays_same_absorb_and_preserves_original_cast(
        client, db_session, push_battle, recorded_dice, monkeypatch, mode, observe_original):
    session, caster, combat, headers, body, ward = push_battle
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 1, 'y': 10},
        'target': {'x': 3, 'y': 5}}
    observer, guest = await prepare_enemy(db_session, session, combat, caster, mode=mode, observer_x=1 if observe_original else 15,
        thunder_resistant=True)
    url = f'/game/combat/{session.id}'
    recorded_dice[0](d20=[1, 1], damage=[4, 4, 5])
    opening = await request(client, 'direct spell to fire', url + '/spell', headers, body)
    original_choice = None
    if observe_original:
        assert opening['action'] == 'reaction_prompt' and recorded_dice[1] == []
        prompt = await guest_prompt(client, 'observer of original spell', url, guest, observer, caster.id)
        original_choice = choice(observer, combat, prompt, 'decline')
        await request(client, 'decline original only', url + '/reaction', guest, original_choice)
        opening = await request(client, 'find same forced cast', url + '/spell', headers, body)
    final = await terminal_forced_move(client, db_session, session=session, combat=combat, hero=caster,
        host=headers, url=url, endpoint='/spell', root=body, root_key=f"spell-confirm:{opening['pending_spell_id']}",
        opening=opening, rolls=recorded_dice[1], original_rolls=[(20, 1), (8, 4), (8, 4), (6, 5), (20, 1)],
        mode=mode, observer=observer, guest=guest, body_damage=4, contact={'x': 4, 'y': 5}, monkeypatch=monkeypatch)
    damage_row, = final['target_results']
    assert damage_row['target_id'] == 'target'
    assert damage_row['damage'] == 4 and damage_row['forced_movement']['distance_ft'] == 10
    assert combat.entity_positions['target'] == {'x': 5, 'y': 5}

    if original_choice:
        prior = await request(client, 'replay original counterspell decline', url + '/reaction', guest, original_choice)
        assert not prior.get('pending_counterspell') and prior['target_results'] == final['target_results']
