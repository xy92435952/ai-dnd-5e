/**
 * AdventureBottomHud — 底部队伍、目标与线索条。
 */
import AdventurePartyHud from './AdventurePartyHud'
import AdventureQuestHud from './AdventureQuestHud'

function AdventureToolButton({
  label,
  hint,
  accessibleName,
  badge = '',
  disabled = false,
  disabledReason = '',
  onClick,
}) {
  const title = disabled ? disabledReason : hint
  return (
    <button
      type="button"
      className="skill-chip adventure-tool-button"
      onClick={onClick}
      disabled={disabled}
      title={title}
      aria-label={accessibleName || `${label}${disabled ? ` unavailable: ${disabledReason}` : `: ${hint}`}`}
    >
      <span className="adventure-tool-label">{label}</span>
      {badge && <span className="adventure-tool-badge">{badge}</span>}
    </button>
  )
}

export default function AdventureBottomHud({
  allMembers,
  activeId,
  controllers,
  questLine,
  clues,
  npcUpdates,
  keyDecisions,
  recentConsequences,
  companionSignals,
  locationGraph,
  onOpenCharacter,
  onOpenJournal,
  onOpenMap,
  onOpenLoot,
}) {
  const hasLocationGraph = Boolean(locationGraph)
  const locationCount = Array.isArray(locationGraph?.nodes) ? locationGraph.nodes.length : 0
  const mapBadge = hasLocationGraph && locationCount > 0 ? `${locationCount} 处` : ''
  const mapDisabledReason = '主持人记录首个已知地点后即可查看地图。'

  return (
    <div className="adventure-bottom-hud" role="region" aria-label="Adventure status">
      <AdventurePartyHud allMembers={allMembers} activeId={activeId} controllers={controllers} onOpenCharacter={onOpenCharacter} />
      <AdventureQuestHud
        questLine={questLine}
        clues={clues}
        npcUpdates={npcUpdates}
        keyDecisions={keyDecisions}
        recentConsequences={recentConsequences}
        companionSignals={companionSignals}
        locationGraph={locationGraph}
        onOpenJournal={onOpenJournal}
      />

      <div className="adventure-bottom-actions" aria-label="Adventure tools">
        <AdventureToolButton
          label="地城图"
          accessibleName={hasLocationGraph ? '地城图 · 查看已知地点和遭遇' : `地城图 · ${mapDisabledReason}`}
          hint="查看已知地点和遭遇"
          badge={mapBadge}
          disabled={!hasLocationGraph}
          disabledReason={mapDisabledReason}
          onClick={onOpenMap}
        />
        <AdventureToolButton
          label="Loot"
          hint="Open discovered rewards and party distribution."
          onClick={onOpenLoot}
        />
        <AdventureToolButton
          label="Journal"
          hint="Open quests, clues, companions, locations, and decisions."
          onClick={() => onOpenJournal?.()}
        />
      </div>
    </div>
  )
}
