"""Resolve blind choices on one immutable Counterspell ability check."""

from copy import deepcopy

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.counterspell_cutting_words import (
    CounterspellCheckDecision, CounterspellCheckParticipant, CounterspellCuttingWordsCheck,
)
from schemas.physical_damage import TouchPosition
from services.banishment_world_service import present_in_scene
from services.character_control_service import is_ai_controlled
from services.combat_area_cutting_words_service import cutting_words_eligibility
from services.combat_core_spell_service import field
from services.combat_reaction_service import get_cutting_words_die, spend_cutting_words_resource
from services.combat_turn_state_service import get_turn_state
from services.counterspell_bardic_service import (
    CHOICE as BARDIC_CHECK, freeze_bardic_counterspell_check, resolve_bardic_counterspell_check,
)
from services.exploration_counter_context import ExplorationCounterContext, save_counter_turn


CUTTING_WORDS_CHECK = 'cutting_words_counterspell_check'
CHECK_CHOICES = {BARDIC_CHECK, CUTTING_WORDS_CHECK}


def _cutting_words_reason(session, combat, actor, caster):
    if not actor or isinstance(actor, dict) or is_ai_controlled(session, actor):
        return '切割之语等待原诗人的操作者。'
    if not caster or not present_in_scene(actor, session) or not present_in_scene(caster, session):
        return '切割之语的参与者已离开原场景。'
    if isinstance(combat, ExplorationCounterContext) and not combat.visible_to(actor, caster):
        return '当前看不见原反制施法者。'
    if reason := cutting_words_eligibility(actor, caster, combat):
        return reason
    positions = combat.entity_positions or {}
    try:
        origin = TouchPosition.model_validate(positions.get(str(actor.id)))
        destination = TouchPosition.model_validate(positions.get(str(field(caster, 'id'))))
    except ValidationError:
        return '缺少可核实的反制施法者位置。'
    if abs(origin.z - destination.z) > 60:
        return '原施法者不在60尺内。'
    return None


def create_counterspell_check(session, combat, actors, finished, parent, result):
    if result.get('automatic'):
        return None
    caster = actors.get(finished.caster_id)
    if not caster:
        return None

    initiative = {str(row['character_id']): pos for pos, row in enumerate(combat.turn_order or [])
                  if row.get('character_id')}
    lore = []
    for actor_id, actor in sorted(actors.items(), key=lambda item: (initiative.get(item[0], len(initiative)), item[0])):
        if actor_id != finished.caster_id and _cutting_words_reason(session, combat, actor, caster) is None:
            lore.append(CounterspellCheckParticipant(actor_id=actor_id, kind=CUTTING_WORDS_CHECK,
                die=get_cutting_words_die(actor)))
    if not lore:
        return None

    participants = []
    if bardic := freeze_bardic_counterspell_check(session, caster, result):
        from services.bardic_inspiration_service import get_bardic_inspiration_die

        participants.append(CounterspellCheckParticipant(actor_id=finished.caster_id, kind=BARDIC_CHECK,
            inspiration=bardic['inspiration'], die=get_bardic_inspiration_die(caster)))
    return CounterspellCuttingWordsCheck(frame_id=finished.id, parent_frame_id=parent.id,
        caster_id=finished.caster_id, result=deepcopy(result), participants=[*participants, *lore])


def current_counterspell_check(check):
    return check.participants[len(check.decisions)] if len(check.decisions) < len(check.participants) else None


def skip_absent_counterspell_participants(actors, check):
    while (participant := current_counterspell_check(check)) and participant.actor_id not in actors:
        check.decisions.append(CounterspellCheckDecision(actor_id=participant.actor_id, kind=participant.kind))


def _unavailable_reason(session, combat, actors, check, participant):
    actor = actors.get(participant.actor_id)
    if participant.kind == BARDIC_CHECK:
        current = freeze_bardic_counterspell_check(session, actor, check.result)
        return ('原诗人激励已变化，可保留原检定。'
                if not current or current['inspiration'] != participant.inspiration else None)
    reason = _cutting_words_reason(session, combat, actor, actors.get(check.caster_id))
    if reason:
        return reason
    if get_cutting_words_die(actor) != participant.die:
        return '原切割之语的激励骰已变化。'
    return None


def counterspell_check_prompt(session, combat, actors, check, *, reaction_id):
    participant = current_counterspell_check(check)
    if participant is None:
        raise HTTPException(409, '原反制检定的选择已完成。')
    actor = actors.get(participant.actor_id)
    caster = actors.get(check.caster_id)
    reason = _unavailable_reason(session, combat, actors, check, participant)
    cutting = participant.kind == CUTTING_WORDS_CHECK
    options = []
    if reason is None:
        options.append({'type': participant.kind,
            'label': f'使用切割之语 {participant.die}' if cutting else f'使用诗人激励 {participant.die}',
            'cost': '反应 + 1次诗人激励' if cutting else f'消耗一个 {participant.die} 激励骰',
            'inspiration_die': participant.die})
    return {
        'type': participant.kind, 'trigger': participant.kind, 'pending_reaction_id': reaction_id,
        'reactor_id': participant.actor_id, 'reactor_character_id': participant.actor_id,
        'reactor_name': field(actor, 'name'), 'caster_id': check.caster_id, 'caster_name': field(caster, 'name'),
        'target_id': check.caster_id, 'can_decline': True, 'can_react': True,
        'context': reason or '各参与者根据同一个原检定选择，所有选择完成后公布成败。',
        'check_roll': {key: deepcopy(check.result[key]) for key in ('d20', 'rolls', 'modifier', 'feature_bonus', 'total')
                       if key in check.result},
        'options': options, 'available_reactions': deepcopy(options),
    }


def resolve_counterspell_check_choice(session, combat, actors, check, *, actor, choice, target_id, roll_dice_func):
    participant = current_counterspell_check(check)
    if (participant is None or participant.actor_id != str(actor.id) or check.caster_id != str(target_id)
            or choice not in {participant.kind, 'decline'}):
        raise HTTPException(409, '选择必须对应原反制检定和当前参与者。')

    effect = None
    if choice != 'decline':
        if reason := _unavailable_reason(session, combat, actors, check, participant):
            raise HTTPException(409, reason)
        if choice == BARDIC_CHECK:
            effect = resolve_bardic_counterspell_check(actor, {'result': check.result, 'inspiration': participant.inspiration},
                use=True, roll_dice_func=roll_dice_func)['bardic_inspiration']
        else:
            roll = roll_dice_func(f'1{participant.die}')['total']
            effect = {'actor_id': str(actor.id), **spend_cutting_words_resource(actor, cutting_words_roll=roll)}
            turn = get_turn_state(combat, actor.id)
            turn['reaction_used'] = True
            save_counter_turn(combat, actor.id, turn)
    check.decisions.append(CounterspellCheckDecision(actor_id=str(actor.id), kind=participant.kind, effect=effect))


def counterspell_check_result(check):
    if current_counterspell_check(check) is not None:
        return None

    result = deepcopy(check.result)
    inspiration = next((d.effect for d in check.decisions if d.kind == BARDIC_CHECK and d.effect), None)
    cuts = [deepcopy(d.effect) for d in check.decisions if d.kind == CUTTING_WORDS_CHECK and d.effect]
    reduction = max((cut['roll'] for cut in cuts), default=0)
    before = result['total']
    total = before + (inspiration['roll'] if inspiration else 0) - reduction
    result.update(total=total, success=total >= result['dc'], cutting_words=cuts, cutting_words_reduction=reduction)
    if inspiration:
        result['bardic_inspiration'] = deepcopy(inspiration)
    return result
