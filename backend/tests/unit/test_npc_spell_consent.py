import json
from pathlib import Path

import pytest
from schemas.authored_module import AuthoredModule
from services.game_combat_setup_service import build_enemy_from_module
from services.spell_consent_service import npc_policy

PACKAGE = Path(__file__).resolve().parents[3] / 'examples/modules/the-last-beacon.json'


@pytest.mark.parametrize('policy', ['refuse', 'same_side', 'any_caster'])
def test_authored_choice_is_validated_and_reaches_encounter(policy):
    package = json.loads(PACKAGE.read_text(encoding='utf-8'))
    monster = package['content']['monsters'][0]
    monster['ai_behavior'] = {'stoneskin_willingness': policy}
    parsed = AuthoredModule.model_validate(package)
    enemy = build_enemy_from_module(parsed.content.monsters[0])
    assert npc_policy(enemy) == policy


@pytest.mark.parametrize('policy', [True, 1, None, 'ANY', ['any_caster'], {'policy':'any_caster'}])
def test_malformed_authored_policy_is_rejected_and_old_data_does_not_accept(policy):
    package = json.loads(PACKAGE.read_text(encoding='utf-8'))
    package['content']['monsters'][0]['ai_behavior'] = {'stoneskin_willingness': policy}
    with pytest.raises(ValueError):
        AuthoredModule.model_validate(package)
    assert npc_policy({'ai_behavior': {'stoneskin_willingness': policy}}) == 'refuse'


def test_unconfigured_and_unknown_legacy_behavior_do_not_imply_willingness():
    assert npc_policy({}) == 'refuse'
    assert npc_policy({'ai_behavior':{'stoneskin_willingness':'any_caster','unknown':True}}) == 'refuse'
