import { formatCombatError } from './combatErrors'

function parseDieFaces(die) {
  const text = String(die || 'd6').trim().toLowerCase().replace(/^d/, '')
  const faces = Number.parseInt(text, 10)
  return [6, 8, 10, 12].includes(faces) ? faces : 6
}

export function getCuttingWordsAbilityCheckOption(actor = {}) {
  const cls = String(actor?.char_class || actor?.class || '').trim().toLowerCase()
  if (cls !== 'bard') return null
  if (Number(actor?.level || 1) < 3) return null
  const resources = actor?.class_resources || {}
  if (Number(resources.bardic_inspiration_remaining || 0) <= 0) return null
  const turnState = actor?.turn_state || actor?.turnState || {}
  if (turnState.reaction_used) return null
  const subclassEffects = actor?.derived?.subclass_effects || {}
  const subclass = String(actor?.subclass || '').trim().toLowerCase()
  if (!subclassEffects.cutting_words && !subclassEffects.lore_bard && !subclass.includes('lore')) {
    return null
  }
  const die = String(subclassEffects.inspiration_die || 'd6').trim().toLowerCase()
  return {
    die: /^d(6|8|10|12)$/.test(die) ? die : 'd6',
    faces: parseDieFaces(die),
  }
}

const SPELL_SHORTCUT_NAMES = {
  bless: '祝福',
  heal: '治愈创伤',
  firebolt: '火焰射线',
  sacred_flame: '神圣烈焰',
}

export function createCombatSkillClickHandler({
  getIsProcessing,
  getIsPlayerTurn,
  getUnavailableReason = () => '',
  getSelectedTarget,
  setError,
  handleAttack,
  setSpellModalOpen,
  setSpellQuickPick,
  setHelpMode,
  handleDash,
  handleDisengage,
  handleDodge,
  handleHealingPotion,
  handleClassFeature,
  handleCheckAction,
  getActorId = () => null,
  beginReadyMove = null,
}) {
  return async function onSkillClick(skill) {
    const blockedReason = getUnavailableReason(skill)
    if (blockedReason) {
      setError(blockedReason)
      return
    }
    if (!skill.available || getIsProcessing() || !getIsPlayerTurn()) return

    try {
      if (skill.mode === 'ready_move' || skill.ready_action_type === 'move') {
        const targetId = skill.targetId || getSelectedTarget()
        if (!targetId) { setError('璇峰厛閫夋嫨鐩爣'); return }
        beginReadyMove?.({
          actorId: getActorId?.(),
          targetId,
          trigger: skill.trigger,
          triggerMatch: skill.trigger_match || skill.triggerMatch,
          conditionText: skill.conditionText || skill.condition_text,
        })
        return
      }

      switch (skill.k) {
        case 'atk':
        case 'sneak':
          if (!getSelectedTarget()) { setError('请先选择目标'); return }
          await handleAttack()
          break
        case 'smite':
          setError('神圣斩击将在命中后自动提示')
          break
        case 'spell':
          setSpellQuickPick?.(null)
          setSpellModalOpen(true)
          break
        case 'bless':
        case 'heal':
        case 'firebolt':
        case 'sacred_flame':
          setSpellQuickPick?.(SPELL_SHORTCUT_NAMES[skill.k] || null)
          setSpellModalOpen(true)
          break
        case 'shield':
          setError('护盾术是反应法术，会在被攻击命中时自动提示')
          break
        case 'shove':
        case 'grapple':
          if (!getSelectedTarget()) { setError('请先选择目标'); return }
          await handleCheckAction?.({ kind: skill.k, targetId: getSelectedTarget(),
            ...(skill.k === 'shove' && skill.shove_type ? { shoveType: skill.shove_type } : {}) })
          break
        case 'rescue_drag':
          if (!getSelectedTarget()) { setError('请先选择倒地同伴'); return }
          await handleCheckAction?.({kind:'rescue_drag',targetId:getSelectedTarget()})
          break
        case 'release_rescue':
          await handleCheckAction?.({kind:'release_rescue'})
          break
        case 'grapple_escape':
          await handleCheckAction?.({ kind: 'grapple_escape' })
          break
        case 'off_attack':
          if (!getSelectedTarget()) { setError('请先选择目标'); return }
          await handleAttack({ isOffhand: true })
          break
        case 'war_magic':
          if (!getSelectedTarget()) { setError('请先选择目标'); return }
          await handleAttack({ useWarMagic: true })
          break
        case 'help':
          setHelpMode(true)
          break
        case 'dash':
          await handleDash?.()
          break
        case 'disg':
          await handleDisengage?.()
          break
        case 'dodge':
          await handleDodge?.()
          break
        case 'lay':
          await handleClassFeature?.('lay_on_hands')
          break
        case 'lay_on_hands_cure_poison':
          await handleClassFeature?.('lay_on_hands_cure_poison')
          break
        case 'lay_on_hands_cure_disease':
          await handleClassFeature?.('lay_on_hands_cure_disease')
          break
        case 'bardic_inspiration':
          await handleClassFeature?.('bardic_inspiration', { target_id: getSelectedTarget() })
          break
        case 'second_wind':
          await handleClassFeature?.('second_wind')
          break
        case 'action_surge':
          await handleClassFeature?.('action_surge')
          break
        case 'arcane_charge':
          await handleClassFeature?.('arcane_charge', { destination: skill.destination })
          break
        case 'weapon_recall':
          await handleClassFeature?.('weapon_recall', { weapon_id: skill.weapon_id })
          break
        case 'rage':
          await handleClassFeature?.('rage')
          break
        case 'cunning_action':
        case 'cunning_action_dash':
          await handleClassFeature?.('cunning_action_dash')
          break
        case 'cunning_action_disengage':
          await handleClassFeature?.('cunning_action_disengage')
          break
        case 'cunning_action_hide':
          await handleClassFeature?.('cunning_action_hide')
          break
        case 'wild_shape':
          await handleClassFeature?.('wild_shape', { form_name: skill.form_name })
          break
        case 'wild_shape_end':
          await handleClassFeature?.('wild_shape_end')
          break
        case 'portent':
          await handleClassFeature?.('portent')
          break
        case 'ki_flurry':
          await handleClassFeature?.('ki_flurry')
          break
        case 'ki_patient_defense':
          await handleClassFeature?.('ki_patient_defense')
          break
        case 'ki_step_of_the_wind_dash':
          await handleClassFeature?.('ki_step_of_the_wind_dash')
          break
        case 'ki_step_of_the_wind_disengage':
          await handleClassFeature?.('ki_step_of_the_wind_disengage')
          break
        case 'divine_sense':
          await handleClassFeature?.('divine_sense')
          break
        case 'pot':
        case 'pot_heal':
          await handleHealingPotion?.()
          break
        default:
          break
      }
    } catch (e) {
      setError(formatCombatError(e))
    }
  }
}
