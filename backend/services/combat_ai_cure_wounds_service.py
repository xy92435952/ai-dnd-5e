"""Server-owned choices for delegated 2014 Cure Wounds."""

from itertools import combinations

from fastapi import HTTPException

from models import Character

from services.artificer_initiate_service import AI_ACTION_SOURCE, FEAT_SOURCES, SOURCE_ID, action_options
from services.combat_core_spell_service import is_cure_wounds, validate_core_spell
from services.dnd_rules import get_effective_hp_max, get_wild_shape_hp
from services.exploration_sleep_service import slot_access
from services.metamagic_service import DISTANT_TOUCH_RANGE_FT, TWINNED_CURE_WOUNDS, points, tune_spell
from services.combat_visibility_service import is_hidden_target
from services.spell_material_service import material_error
from services.spell_service import spell_service
from services.wild_shape_service import active_form

AI_DISTANT_CURE = '_distant_cure_wounds'
SPELL_NAME = '治愈创伤'


def _healing_payment(resource, level):
    if resource == SOURCE_ID:
        return '奇械师入门免费次数'
    if resource in FEAT_SOURCES:
        return f'奇械师入门 · {level}环法术位'
    return f'{level}环法术位'


def healing_hp(target):
    form = active_form(target)
    if form and (form_hp := get_wild_shape_hp(target)) > 0:
        return form_hp, form['hp']
    return target.hp_current, get_effective_hp_max(target)


def _healing_priority(current, maximum):
    return 120 if current <= 0 else 65 if current / maximum < .5 else 10


async def cure_wounds_options(db, session, combat, caster, party, enemies):
    spell = spell_service.get(SPELL_NAME)
    if not spell or not is_cure_wounds(spell):
        return []
    feat = action_options(caster)
    payments = [row for row in feat['options'] if row['resource'] in FEAT_SOURCES] if feat and feat['spell'] == SPELL_NAME else []

    tuned = {}
    for mode in ('distant', 'twinned'):
        try:
            tuned[mode] = tune_spell(caster, spell, mode, spell_level=1)
        except HTTPException:
            continue  # Ordinary feat choices remain available without Metamagic.
    distant, twinned = tuned.get('distant'), tuned.get('twinned')
    slot_payments = [{'resource': None, 'level': level} for level in range(1, 10)
        if (caster.spell_slots or {}).get(spell_service.slot_key(level), 0) > 0
        and slot_access(caster, level, SPELL_NAME)[0]] if tuned else []
    distant_payments = [*payments, *slot_payments] if distant else []
    twinned_limit = points(caster) if twinned else 0
    twinned_payments = [row for row in [*payments, *slot_payments] if row['level'] <= twinned_limit]
    if not payments and not distant_payments and not twinned_payments:
        return []

    combatants = {str(row.get('character_id')) for row in combat.turn_order or ()}
    participants = [*party, *enemies]
    geometry = dict(session=session, name=SPELL_NAME, caster=caster, caster_id=str(caster.id),
        positions=combat.entity_positions or {}, grid=combat.grid_data or {}, enemies=enemies)
    options = []
    touch_targets = []
    for target in party:
        current, maximum = healing_hp(target)
        if str(target.id) not in combatants or current >= maximum:
            continue
        ids = [str(target.id)]
        score = _healing_priority(current, maximum)
        try:
            await validate_core_spell(db, **geometry, spell=spell, target_ids=ids)
        except HTTPException as exc:
            if not distant or not distant_payments or exc.status_code != 400:
                continue
            try:
                await validate_core_spell(db, **geometry, spell=distant, target_ids=ids)
            except HTTPException:
                continue
            chosen_spell, chosen_payments = distant, distant_payments
        else:
            chosen_spell, chosen_payments = spell, payments
            if twinned_payments and (target.id == caster.id or not is_hidden_target(target.conditions)):
                touch_targets.append((ids[0], score))

        for row in chosen_payments:
            resource, level = row['resource'], row['level']
            if material_error(caster, chosen_spell, others=participants, target_ids=ids, spell_resource=resource):
                continue
            payment = _healing_payment(resource, level)
            option = {'action_type': 'spell', 'action_name': SPELL_NAME, 'target_id': ids[0],
                'spell_level': level, 'move_first': False, 'payment': payment,
                'reason': '救起倒地同伴' if current <= 0 else '治疗负伤同伴', '_score': score}
            if resource:
                option[AI_ACTION_SOURCE] = resource
            if chosen_spell is distant:
                option.update({AI_DISTANT_CURE: True, 'metamagic': 'distant',
                    'payment': f'{payment} · 远程法术（1点术法点）'})
            options.append(option)
    touch_targets.sort(key=lambda target: (-target[1], target[0]))
    for (first, first_score), (second, second_score) in combinations(touch_targets, 2):
        ids = [first, second]
        for row in twinned_payments:
            resource, level = row['resource'], row['level']
            if material_error(caster, twinned, others=participants, target_ids=ids, spell_resource=resource):
                continue
            payment = _healing_payment(resource, level)
            options.append({'action_type': 'spell', 'action_name': SPELL_NAME, 'target_id': first,
                'target_ids': ids, 'spell_level': level, 'move_first': False, 'metamagic': 'twinned',
                'payment': f'{payment} · 孪生法术（{level}点术法点）', 'reason': '治疗两个触及范围内的负伤同伴',
                '_score': first_score + second_score // 2, TWINNED_CURE_WOUNDS: True,
                **({AI_ACTION_SOURCE: resource} if resource else {})})
    if twinned_payments and touch_targets:
        options.extend(_twinned_ready_options(session, combat, caster, party, participants,
            twinned, twinned_payments, touch_targets))
    return options


def _twinned_ready_options(session, combat, caster, party, participants, spell, payments, touch_targets):
    from services.combat_ai_illusion_service import planned_illusion_triggers
    from services.combat_ready_action_service import ready_grid_distance
    from services.dnd_rules import can_receive_ordinary_healing
    from services.weapon_bond_service import plane_of

    triggers = [row for row in planned_illusion_triggers(session, combat, caster, participants)
        if row['id'] in {'any_movement', 'enters_reach'}]
    if not triggers:
        return []
    target_id = triggers[0]['target_id']
    scores = [score for _, score in touch_targets[:2]]
    if len(scores) == 1:
        triggers = [row for row in triggers if row['id'] == 'enters_reach']
        mover = next((target for target in party if str(target.id) == target_id), None)
        if not triggers or mover is None or target_id == touch_targets[0][0] or not can_receive_ordinary_healing(mover):
            return []
        current, maximum = healing_hp(mover)
        positions = combat.entity_positions or {}
        distance = ready_grid_distance(positions[str(caster.id)], positions[target_id], include_elevation=True)
        if (current >= maximum or distance is None or distance > 6
                or plane_of(mover, session).casefold() != plane_of(caster, session).casefold()):
            return []
        scores.append(_healing_priority(current, maximum))
    score = min(max(scores) + min(scores) // 2 - 2, 99)
    options = []
    for row in payments:
        resource, level = row['resource'], row['level']
        if material_error(caster, spell, others=participants, spell_resource=resource):
            continue
        payment = _healing_payment(resource, level)
        options.append({'action_type': 'ready_spell', 'action_name': SPELL_NAME,
            'target_id': target_id, 'spell_level': level, 'move_first': False, 'metamagic': 'twinned',
            'payment': f'{payment} · 孪生法术（{level}点术法点）',
            'reason': '等待指定生物移动，触发后再选择两个可触及的同伴',
            '_score': score, TWINNED_CURE_WOUNDS: True, '_ready_spell_triggers': triggers,
            **({AI_ACTION_SOURCE: resource} if resource else {})})
    return options


async def validate_twinned_ai_targets(db, session, combat, caster, spell, target_ids, enemies, *, paid=False):
    if not is_cure_wounds(spell) or not spell.get(TWINNED_CURE_WOUNDS) or spell.get('range') != 1:
        raise HTTPException(409, '原孪生治愈创伤的施法数据已改变，请刷新。')
    ids = await validate_core_spell(db, session=session, name=SPELL_NAME, spell=spell,
        caster=caster, caster_id=str(caster.id), positions=combat.entity_positions or {},
        grid=combat.grid_data or {}, enemies=enemies, target_ids=target_ids, check_casting=not paid)
    combatants = {str(row.get('character_id')) for row in combat.turn_order or ()}
    for identity in ids:
        target = await db.get(Character, identity) if identity in combatants else None
        if target is None or (identity != str(caster.id) and is_hidden_target(target.conditions)):
            raise HTTPException(400, '请选择当前战场上可触及的两个同伴。')
    return ids


async def paid_twinned_targets_valid(db, session, combat, caster, context, enemies):
    ids = context.get('target_ids') or []
    if not ids or context['spell_target'] != ids[0]:
        raise HTTPException(409, '原孪生治愈创伤缺少已付目标，请刷新。')
    try:
        await validate_twinned_ai_targets(db, session, combat, caster, context['spell_data'], ids, enemies, paid=True)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        return False
    return True


async def paid_distant_target_valid(db, session, combat, caster, context, enemies):
    """Keep the original 30-foot spell and recheck geometry without repricing it."""
    spell = context['spell_data']
    if not is_cure_wounds(spell) or spell.get('range') != DISTANT_TOUCH_RANGE_FT // 5:
        raise HTTPException(409, '原远程治愈创伤的施法射程已改变，请刷新。')
    try:
        await validate_core_spell(db, session=session, name=context['spell_name'], spell=spell,
            caster=caster, caster_id=str(caster.id), positions=combat.entity_positions or {},
            grid=combat.grid_data or {}, enemies=enemies, target_ids=[str(context['spell_target'])],
            check_casting=False)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        return False
    return True
