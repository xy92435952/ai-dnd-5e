import { useMemo } from 'react'
import {
  buildAoeCells,
  buildGridTerrainSets,
  buildInitiativeChips,
  buildThreatCells,
  canActInCombatTurn,
  getCameraWindow,
  getCombatSkillBar,
  getCurrentTurnLabel,
  getPlayerAvailableSpells,
  getPlayerSpellIssues,
  isMyCombatTurn,
  isPlayerCombatTurn,
} from '../utils/combat'

export function useCombatDerivedState({
  combat,
  session,
  room,
  myCharacterId,
  playerId,
  controlledCharacterIds,
  selectedTarget,
  showThreat,
  aoePreview,
  aoeHover,
  aoeLockedCenter,
  spells,
  playerKnownSpells,
  playerCantrips,
  playerClass,
  skillBarV10,
  gridWidth,
  gridHeight,
  viewWidth,
  viewHeight,
}) {
  const { entity_positions: entityPositions = {}, entities = {} } = combat || {}
  const effectivePlayerId = Array.isArray(controlledCharacterIds)
    ? playerId : (room && myCharacterId ? myCharacterId : playerId)
  const controlledCharacter = useMemo(() => {
    const entity = effectivePlayerId ? entities[effectivePlayerId] : null
    if (!entity) return null
    const sheet = [session?.player, ...(session?.companions || [])]
      .find(character => character?.id === effectivePlayerId)
    // Combat entities contain current tactical values, while the session sheet
    // carries equipment and class detail. Match by ID so switching control never
    // borrows the primary hero's inventory.
    return sheet ? { ...sheet, ...entity } : entity
  }, [effectivePlayerId, entities, session])

  const isMyTurnMP = useMemo(() =>
    isMyCombatTurn({ room, combat, myCharacterId, controlledCharacterIds }),
  [room, combat, myCharacterId, controlledCharacterIds])

  const currentTurnLabel = useMemo(() =>
    getCurrentTurnLabel({ room, combat }),
  [room, combat])

  const spellSelection = useMemo(() => ({
      spells,
      racialCantrip: controlledCharacter?.class_resources?.racial_cantrip,
      cantripCasting: controlledCharacter?.derived?.cantrip_casting,
      tome: controlledCharacter?.derived?.pact_tome,
      maskOfManyFaces: controlledCharacter?.derived?.eldritch_invocations?.mask_of_many_faces === true,
      knownSpells: [
        ...(controlledCharacter?.known_spells || playerKnownSpells || []),
        ...(controlledCharacter?.prepared_spells || []),
      ],
      cantrips: [...(controlledCharacter?.cantrips || playerCantrips || []),
        ...(controlledCharacter?.derived?.illusion_cantrip?.selected ? [controlledCharacter.derived.illusion_cantrip.selected.name] : [])],
      playerClass: controlledCharacter?.char_class || playerClass,
      feats: controlledCharacter?.feats || [],
      identityRecord: controlledCharacter?.class_resources?.spell_identity_record,
    }),
  [spells, controlledCharacter, playerKnownSpells, playerCantrips, playerClass])
  const playerAvailableSpells = useMemo(() => getPlayerAvailableSpells(spellSelection), [spellSelection])
  const spellIdentityIssues = useMemo(() => getPlayerSpellIssues(spellSelection), [spellSelection])

  const threatCells = useMemo(() =>
    buildThreatCells({ showThreat: showThreat && !!combat, entityPositions, entities }),
  [showThreat, combat, entityPositions, entities])

  const playerPos = effectivePlayerId ? entityPositions[effectivePlayerId] : null

  const aoeCells = useMemo(() =>
    buildAoeCells({ aoePreview, aoeHover: aoeLockedCenter || aoeHover, origin: playerPos, gridData: combat?.grid_data }),
  [aoePreview, aoeHover, aoeLockedCenter, playerPos, combat?.grid_data])

  const cam = getCameraWindow({
    playerPos,
    totalWidth: gridWidth,
    totalHeight: gridHeight,
    viewWidth,
    viewHeight,
  })
  const currentTurnEntry = combat?.turn_order?.[combat?.current_turn_index ?? 0]
  const isPlayerTurn = isPlayerCombatTurn(combat)
  const canActThisTurn = canActInCombatTurn({ room, combat, myCharacterId, controlledCharacterIds, actorId: effectivePlayerId })
  const { walls, hazards, objectives, terrainDetails } = buildGridTerrainSets(combat?.grid_data || {})
  const selectedTargetEntity = selectedTarget ? entities[selectedTarget] : null
  const initiativeChips = buildInitiativeChips({
    turnOrder: combat?.turn_order || [],
    currentTurnIndex: combat?.current_turn_index ?? 0,
    entities,
  })
  const skillBar = getCombatSkillBar(skillBarV10)

  return {
    entityPositions,
    entities,
    playerPos,
    effectivePlayerId,
    cam,
    currentTurnEntry,
    isPlayerTurn,
    canActThisTurn,
    isMyTurnMP,
    currentTurnLabel,
    walls,
    hazards,
    objectives,
    terrainDetails,
    selectedTargetEntity,
    controlledCharacter,
    initiativeChips,
    skillBar,
    playerAvailableSpells,
    spellIdentityIssues,
    threatCells,
    aoeCells,
  }
}
