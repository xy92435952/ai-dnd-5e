"""A persistent, ordered end-turn save phase, before ticking or advancing a turn."""
from copy import deepcopy

from fastapi import HTTPException

from services.bardic_inspiration_service import get_bardic_inspiration_die
from services.combat_confusion_service import resolve_confusion_end_of_turn_save
from services.combat_repeat_save_service import (
    apply_end_save_result, has_repeat_save, resolve_repeat_save_end_of_turn_saves,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_character_rules import normalize_condition
from services.indomitable_service import PENDING_INDOMITABLE, build_indomitable_prompt, can_reroll_save


def resolve_player_end_saves(character, combat, req, *, spell_sources, delay=False, resume=None):
    """Roll at most up to the next choice. Completed saves are never rolled again."""
    if resume is None:
        use_bardic = bool(getattr(req, 'use_bardic_inspiration', False))
        if use_bardic:
            if not has_repeat_save(character, combat=combat, entity_id=str(character.id)):
                raise HTTPException(400, 'No end-of-turn saving throw available for Bardic Inspiration.')
            if get_bardic_inspiration_die(character) not in {'d6', 'd8', 'd10', 'd12'}:
                raise HTTPException(400, 'No valid Bardic Inspiration die available.')
        keys = list(dict.fromkeys(normalize_condition(c) for c in character.conditions or []))
        # Preserve the established Confusion-before-other-saves ordering.
        keys = (['confused'] if 'confused' in keys else []) + [k for k in keys if k != 'confused']
        phase = {'remaining': keys, 'results': [], 'use_bardic': use_bardic, 'bardic_spent': False}
    else:
        phase = deepcopy(resume)
    while phase['remaining']:
        condition = phase['remaining'].pop(0)
        options = dict(entity_id=str(character.id), actor_name=character.name, combat=combat,
                       spell_sources=spell_sources, defer_effects=True)
        if condition == 'confused':
            result = resolve_confusion_end_of_turn_save(character, **options)
        else:
            results = resolve_repeat_save_end_of_turn_saves(character, **options, only_condition=condition,
                use_bardic_inspiration=phase['use_bardic'] and not phase['bardic_spent'])
            result = results[0] if results else None
        if result is None:
            continue
        if (result['save'].get('bardic_inspiration') or {}).get('spent'):
            phase['bardic_spent'] = True
        if can_reroll_save(character, result['save']):
            prompt = build_indomitable_prompt(character, combat, result['save'],
                context=f'{result.get("spell_name") or condition}回合末豁免',
                continuation={'kind': 'end_turn', 'turn_token': req.expected_turn_token,
                    'request': req.model_dump(), 'delay': delay, 'phase': phase, 'result': result})
            state = get_turn_state(combat, character.id)
            state[PENDING_INDOMITABLE] = prompt
            save_turn_state(combat, character.id, state)
            return phase, prompt
        phase['results'].append(apply_end_save_result(character, result))
    return phase, None
