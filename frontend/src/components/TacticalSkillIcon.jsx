/**
 * TacticalSkillIcon — 统一 1.6px 描边的暗黑奇幻单线 SVG 战斗技能图标集
 * 彻底替换原先混杂的 Unicode 符号（☉/»/↶）、裸汉字（援）与系统 Emoji。
 */
export default function TacticalSkillIcon({ skillKey = '', kind = 'action', className = 'tactical-skill-svg' }) {
  const k = String(skillKey || '').toLowerCase()

  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      width="22"
      height="22"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {renderSkillPath(k, kind)}
    </svg>
  )
}

function renderSkillPath(k, kind) {
  switch (k) {
    case 'atk':
    case 'off_attack':
    case 'war_magic':
      return (
        <>
          <path d="M14.5 17.5L3 6V3h3l11.5 11.5" />
          <path d="M13 19l6-6" />
          <path d="M16 16l4 4" />
          <path d="M19 21l2-2" />
        </>
      )
    case 'sneak':
    case 'cunning_action_hide':
      return (
        <>
          <path d="M14 4l6 6-9.5 9.5L4 20l.5-6.5L14 4z" />
          <path d="M11 7l6 6" />
        </>
      )
    case 'smite':
    case 'sacred_flame':
      return (
        <>
          <polygon points="12 2 15 9 22 12 15 15 12 22 9 15 2 12 9 9 12 2" />
          <circle cx="12" cy="12" r="2.2" />
        </>
      )
    case 'shove':
      return (
        <>
          <path d="M12 22s7-3.6 7-9.5V5.2L12 2.5 5 5.2v7.3C5 18.4 12 22 12 22z" />
          <path d="M9 12h6" />
          <path d="M12.5 9l3 3-3 3" />
        </>
      )
    case 'dodge':
    case 'ki_patient_defense':
    case 'shield':
      return (
        <>
          <path d="M12 22s7.5-3.8 7.5-10V5l-7.5-2.8L4.5 5v7c0 6.2 7.5 10 7.5 10z" />
          <path d="M12 7v9" />
          <path d="M8.5 10.5L12 7l3.5 3.5" />
        </>
      )
    case 'second_wind':
    case 'heal':
    case 'lay':
    case 'lay_on_hands_cure_poison':
    case 'lay_on_hands_cure_disease':
      return (
        <>
          <path d="M12 21s-7-4.4-8.5-9.2C2.3 8 4.8 4.5 8.3 4.5c1.6 0 2.9.8 3.7 2 .8-1.2 2.1-2 3.7-2 3.5 0 6 3.5 4.8 7.3C19 16.6 12 21 12 21z" />
          <path d="M12 9v5" />
          <path d="M9.5 11.5h5" />
        </>
      )
    case 'action_surge':
    case 'arcane_charge':
      return <polygon points="13 2 4 14 11.5 14 10.5 22 20 10 12.5 10 13 2" />
    case 'dash':
    case 'cunning_action_dash':
    case 'ki_step_of_the_wind_dash':
      return (
        <>
          <path d="M4 15h9.5a3.5 3.5 0 1 0-3-5.3" />
          <path d="M3 19h12.5a3 3 0 1 1-2.6 4.5" />
          <path d="M6 11h4" />
        </>
      )
    case 'disg':
    case 'cunning_action_disengage':
      return (
        <>
          <path d="M9 14L4 9l5-5" />
          <path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11" />
        </>
      )
    case 'help':
    case 'bardic_inspiration':
    case 'bless':
      return (
        <>
          <circle cx="12" cy="12" r="8.5" />
          <polygon points="12 6.5 13.7 10.3 17.5 12 13.7 13.7 12 17.5 10.3 13.7 6.5 12 10.3 10.3 12 6.5" />
        </>
      )
    case 'grapple':
    case 'grapple_escape':
      return (
        <>
          <path d="M9.5 14.5l-2 2a3.2 3.2 0 0 1-4.5-4.5l3-3a3.2 3.2 0 0 1 4.5 0" />
          <path d="M14.5 9.5l2-2a3.2 3.2 0 0 1 4.5 4.5l-3 3a3.2 3.2 0 0 1-4.5 0" />
          <line x1="9" y1="15" x2="15" y2="9" />
        </>
      )
    case 'rescue_drag':
    case 'release_rescue':
      return (
        <>
          <path d="M7 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6z" />
          <path d="M3.5 20v-1.5A4.5 4.5 0 0 1 8 14h2.5" />
          <path d="M14 15h7" />
          <path d="M18 12l3 3-3 3" />
        </>
      )
    case 'pot':
    case 'pot_heal':
      return (
        <>
          <path d="M9.5 3h5" />
          <path d="M10.5 3v3.5L6.8 12a5.8 5.8 0 0 0 4.8 9h.8a5.8 5.8 0 0 0 4.8-9l-3.7-5.5V3" />
          <path d="M8 15h8" />
        </>
      )
    case 'rage':
    case 'firebolt':
      return (
        <>
          <path d="M12 2.5c2.2 3.2 5.5 5.7 5.5 10.2a5.5 5.5 0 1 1-11 0c0-2.6 1.3-4.8 3-6.7.3 1.8 1.5 2.8 2.5 3-.4-2.3.2-4.6 0-6.5z" />
        </>
      )
    case 'wild_shape':
    case 'wild_shape_end':
      return (
        <>
          <circle cx="7" cy="9" r="1.6" />
          <circle cx="11" cy="6.5" r="1.6" />
          <circle cx="15.5" cy="7.2" r="1.6" />
          <circle cx="18" cy="10.8" r="1.5" />
          <path d="M12 12c-3 0-5.5 2.4-5.5 5.2 0 1.8 1.4 2.8 3.2 2.8 1.2 0 1.8-.4 2.8-.4s1.6.4 2.8.4c1.8 0 3.2-1 3.2-2.8C18.5 14.4 15.5 12 12 12z" />
        </>
      )
    case 'spell':
    case 'portent':
    default:
      if (kind === 'item') {
        return (
          <>
            <path d="M9.5 3h5" />
            <path d="M10.5 3v3.5L6.8 12a5.8 5.8 0 0 0 4.8 9h.8a5.8 5.8 0 0 0 4.8-9l-3.7-5.5V3" />
          </>
        )
      }
      if (kind === 'move') {
        return (
          <>
            <path d="M5 12h14" />
            <path d="M13 6l6 6-6 6" />
          </>
        )
      }
      if (kind === 'attack') {
        return (
          <>
            <path d="M14.5 17.5L3 6V3h3l11.5 11.5" />
            <path d="M13 19l6-6" />
          </>
        )
      }
      return (
        <>
          <circle cx="12" cy="12" r="8.5" />
          <polygon points="12 5.5 14 10 18.5 12 14 14 12 18.5 10 14 5.5 12 10 10 12 5.5" />
        </>
      )
  }
}
