"""Server-owned choices for delegated 2014 Cure Wounds."""

from fastapi import HTTPException

from services.artificer_initiate_service import AI_ACTION_SOURCE, FEAT_SOURCES, SOURCE_ID, action_options
from services.combat_core_spell_service import is_cure_wounds, validate_core_spell
from services.dnd_rules import get_effective_hp_max
from services.exploration_sleep_service import slot_access
from services.metamagic_service import DISTANT_TOUCH_RANGE_FT, tune_spell
from services.spell_material_service import material_error
from services.spell_service import spell_service

AI_DISTANT_CURE = '_distant_cure_wounds'
SPELL_NAME = '治愈创伤'


async def cure_wounds_options(db, session, combat, caster, party, enemies):
    spell = spell_service.get(SPELL_NAME)
    if not spell or not is_cure_wounds(spell):
        return []
    feat = action_options(caster)
    payments = [row for row in feat['options'] if row['resource'] in FEAT_SOURCES] if feat and feat['spell'] == SPELL_NAME else []

    distant = None
    distant_payments = list(payments)
    try:
        distant = tune_spell(caster, spell, 'distant')
    except HTTPException:
        pass  # The ordinary feat choices remain available without Metamagic.
    if distant:
        for level in range(1, 10):
            if ((caster.spell_slots or {}).get(spell_service.slot_key(level), 0) > 0
                    and slot_access(caster, level, SPELL_NAME)[0]):
                distant_payments.append({'resource': None, 'level': level})
    if not payments and not (distant and distant_payments):
        return []

    combatants = {str(row.get('character_id')) for row in combat.turn_order or ()}
    participants = [*party, *enemies]
    geometry = dict(session=session, name=SPELL_NAME, caster=caster, caster_id=str(caster.id),
        positions=combat.entity_positions or {}, grid=combat.grid_data or {}, enemies=enemies)
    options = []
    for target in party:
        maximum = get_effective_hp_max(target)
        if str(target.id) not in combatants or target.hp_current >= maximum:
            continue
        ids = [str(target.id)]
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

        for row in chosen_payments:
            resource, level = row['resource'], row['level']
            if material_error(caster, chosen_spell, others=participants, target_ids=ids, spell_resource=resource):
                continue
            if resource == SOURCE_ID:
                payment = '奇械师入门免费次数'
            elif resource in FEAT_SOURCES:
                payment = f'奇械师入门 · {level}环法术位'
            else:
                payment = f'{level}环法术位'
            score = 120 if target.hp_current <= 0 else 65 if target.hp_current / maximum < .5 else 10
            option = {'action_type': 'spell', 'action_name': SPELL_NAME, 'target_id': ids[0],
                'spell_level': level, 'move_first': False, 'payment': payment,
                'reason': '救起倒地同伴' if target.hp_current <= 0 else '治疗负伤同伴', '_score': score}
            if resource:
                option[AI_ACTION_SOURCE] = resource
            if chosen_spell is distant:
                option.update({AI_DISTANT_CURE: True, 'metamagic': 'distant',
                    'payment': f'{payment} · 远程法术（1点术法点）'})
            options.append(option)
    return options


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
