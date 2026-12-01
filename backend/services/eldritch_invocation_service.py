"""Learn and use verified 2014 Eldritch Invocations."""

from fastapi import HTTPException

from services.dnd_rules import _normalize_class
from services.spell_component_service import field


MASK_OF_MANY_FACES = 'mask_of_many_faces'
MASK_NAME = 'Mask of Many Faces'
KEY = 'invocations_known'
CHOICE_LEVELS = (2, 2, 5, 7, 9, 12, 15, 18)


def _capacity(character):
    if _normalize_class(field(character, 'char_class', '') or '') != 'Warlock':
        return 0
    return sum(field(character, 'level', 0) >= minimum for minimum in CHOICE_LEVELS)


def _known(character):
    resources = field(character, 'class_resources', {}) or {}
    choices = resources.get(KEY, []) if isinstance(resources, dict) else None
    if not isinstance(choices, list) or any(not isinstance(choice, str) or not choice.strip() for choice in choices):
        return None
    return choices


def has_mask_of_many_faces(character):
    return bool(_capacity(character) and any(
        choice in {MASK_OF_MANY_FACES, MASK_NAME} for choice in (_known(character) or ())
    ))


def learning_view(character):
    capacity = _capacity(character)
    if not capacity:
        return None
    known = _known(character)
    return {
        'mask_of_many_faces': has_mask_of_many_faces(character),
        'choices_remaining': max(0, capacity - len(known)) if known is not None else 0,
    }


def learn_mask_of_many_faces(character, policy):
    known = _known(character)
    capacity = _capacity(character)
    if not capacity:
        raise HTTPException(400, '邪术师至少达到2级才可学习魔能祈唤。')
    if known is None:
        raise HTTPException(409, '原魔能祈唤记录无法验证。')
    if has_mask_of_many_faces(character):
        raise HTTPException(409, '已学习万面大师。')
    if len(known) >= capacity:
        raise HTTPException(409, '没有剩余的魔能祈唤选择。')
    if 'PHB2014' not in policy.allowed_books:
        raise HTTPException(400, '当前战役没有开启该魔能祈唤的2014玩家手册来源。')
    character.class_resources = {**(character.class_resources or {}), KEY: [*known, MASK_OF_MANY_FACES]}


def require_mask_of_many_faces(character, spell_level):
    if spell_level != 1 or not has_mask_of_many_faces(character):
        raise HTTPException(400, '须已学习万面大师，才能随意施放一环易容术。')
