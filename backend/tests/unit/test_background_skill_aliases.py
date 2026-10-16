import pytest
from services.dnd_dice import roll_skill_check
from services.character_creation_service import build_proficient_skills


@pytest.mark.parametrize('legacy,skill,ability', [('医药','医疗','wis'), ('欺骗','欺瞒','cha'), ('威吓','恐吓','cha')])
def test_legacy_background_proficiency_uses_correct_ability_and_bonus(legacy, skill, ability):
    result = roll_skill_check(character={
        'proficient_skills':[legacy], 'derived':{'proficiency_bonus':2, 'ability_modifiers':{'wis':1,'cha':3}},
    }, skill=skill, dc=12, d20_roller=lambda _: {'rolls':[10], 'total':10})
    assert result['proficient']
    assert result['ability'] == ability
    assert result['modifier'] == (1 if ability == 'wis' else 3) + 2


def test_background_alias_does_not_duplicate_existing_skill():
    assert build_proficient_skills(cls_key='Cleric', class_label='牧师',
        selected_skills=['医疗','说服'], background_skills=['医药','宗教']) == ['医疗','说服','宗教']
