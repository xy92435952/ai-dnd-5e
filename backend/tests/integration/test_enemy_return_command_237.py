"""Check standalone enemy arrival and the receipt after leaving combat."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from tests.integration.test_banishment_return_hazards import hazard_battle, turn_hazard_battle  # noqa: F401
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest, guest_prompt
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('end_combat', [False, True])
async def test_enemy_arrival_command_owns_original_damage(client, db_session, turn_hazard_battle, recorded_dice,
        end_combat):
    session, hero, _, combat, owner, url = turn_hazard_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemy_id = enemies[0]['id']
    enemies[0].update(char_class='Wizard', equipment={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': enemies}
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[enemy_id], spell_level=4, cast_id='command-return')
    combat.grid_data = {**combat.grid_data, '15_10': deepcopy(combat.grid_data['1_2'])}
    token = turn_token(combat)
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=13)
    await db_session.flush()
    path = '/end' if end_combat else '/concentration/end'
    body = {'request_id': str(uuid4()), 'combat_id': str(combat.id)}
    if end_combat:
        hero.concentration = None
    else:
        body['character_id'] = hero.id
    await db_session.commit()
    queue, rolls = recorded_dice
    queue(d20=[1], damage=[5])
    opening = await request(client, 'standalone-command-open', url + path, owner, body)
    assert opening.get('pending_counterspell') and not opening['combat_over'], opening['banishment_return']['hazards']
    assert opening.get('reaction_prompt') is None and opening['banishment_return']['pending_reaction_id'] is None
    assert await request(client, 'standalone-command-wait-replay', url + path, owner, body) == opening
    prompt = await guest_prompt(client, 'standalone-observer', url, guest, observer, enemy_id)
    answer = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    resolved = await request(client, 'standalone-command-close', url + '/reaction', guest, answer)
    assert resolved['combat_over'] is end_combat and not resolved.get('pending_counterspell')
    assert resolved['turn_state']['reaction_used']
    assert resolved['banishment_return']['hazards'][0]['final_damage'] == 5
    assert await request(client, 'standalone-command-close-replay', url + '/reaction', guest, answer) == resolved
    final = await request(client, 'standalone-command-final', url + path, owner, body)
    assert final['combat_over'] is end_combat and not final.get('pending_counterspell')
    hazard, = final['banishment_return']['hazards']
    assert hazard['target_id'] == enemy_id and hazard['hp_after'] == 95 and hazard['rolled_damage'] == 5
    assert hazard['absorb_elements']['counterspelled'] is True
    if not end_combat:
        await db_session.refresh(combat)
        assert turn_token(combat) == token
    assert await request(client, 'standalone-command-final-replay', url + path, owner, body) == final
    assert rolls == [(6, 5), (20, 1)]
