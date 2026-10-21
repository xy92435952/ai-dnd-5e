from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.combat_precision_attack_service import offer_precision_attack


@pytest.mark.parametrize('hit,fumble,known,remaining,maneuver,offered', [
    (False, False, ['precision'], 1, None, True),
    (True, False, ['precision'], 1, None, False),
    (False, True, ['precision'], 1, None, False),
    (False, False, ['trip'], 1, None, False),
    (False, False, [], 1, None, False),
    (False, False, ['precision'], 0, None, False),
    (False, False, ['precision'], 1, {'name': 'lunging'}, False),
])
def test_precision_prompt_eligibility_does_not_spend_or_change_the_original_roll(hit, fumble, known, remaining, maneuver, offered):
    character = SimpleNamespace(id='fighter', name='Fighter', char_class='Fighter', subclass='Battle Master', level=3,
        class_resources={'superiority_dice_remaining': remaining, 'maneuvers_known': known})
    pending = {'pending_attack_id': 'attack', 'target_id': 'enemy', 'maneuver': maneuver,
        'attack_roll': {'hit': hit, 'is_fumble': fumble, 'd20': 1 if fumble else 8, 'attack_total': 13, 'target_ac': 15}}
    original = deepcopy(pending['attack_roll'])
    origin = {'key': 'attack:intent', 'payload': {'request_id': 'intent'}}
    prompt = offer_precision_attack(character, SimpleNamespace(id='combat'), pending, origin=origin)
    assert bool(prompt) == offered
    assert pending['attack_roll'] == original
    assert character.class_resources['superiority_dice_remaining'] == remaining
    if offered:
        assert prompt['reactor_character_id'] == 'fighter'
        origin['payload']['request_id'] = 'changed'
        assert pending['attack_origin']['payload']['request_id'] == 'intent'


async def test_legacy_precision_button_cannot_spend_a_die_without_an_attack(monkeypatch):
    from tests.unit.test_combat_maneuver_known_choices import FakeActor, FakeDb, FakeSession, FakeCombat
    from services import combat_maneuver_service as service
    actor = FakeActor()
    actor.class_resources['maneuvers_known'] = ['precision']
    def forbidden(*args):
        raise AssertionError('No die is rolled outside the attack')
    monkeypatch.setattr(service, 'roll_dice', forbidden)
    with pytest.raises(service.CombatManeuverError, match='本次攻击检定后的战技选择'):
        await service.resolve_maneuver(FakeDb(actor), session=FakeSession(), combat=FakeCombat(), maneuver_name='precision', target_id='orc-1')
    assert actor.class_resources['superiority_dice_remaining'] == 2
