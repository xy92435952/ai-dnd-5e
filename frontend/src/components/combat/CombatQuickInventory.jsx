import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import CharacterCommandRecovery from '../inventory/CharacterCommandRecovery'
import WeaponGripControls from '../inventory/WeaponGripControls'
import HeldCastingItems from '../inventory/HeldCastingItems'
import { getHeldCastingItems } from '../../utils/heldCastingItems'
import { getCombatTurnToken } from '../../utils/combat'
import { charactersApi } from '../../api/client'
import {
  getInventoryItemLabel,
  getInventoryUseProfile,
  getInventoryUseSuccessText,
  isUsableInventoryItem,
  mergeConsumableUseResult,
  normalizeInventoryItem,
  stackInventoryItems,
} from '../../utils/inventory'

const subscribeCommands = callback => {
  window.addEventListener('character-command-change', callback)
  return () => window.removeEventListener('character-command-change', callback)
}

export default function CombatQuickInventory({
  session,
  combat,
  controlledCharacter,
  onRefresh,
  turnState,
  isPlayerTurn = true,
  disabled = false,
  onSessionChange,
  onTurnStateChange,
  onError,
}) {
  const busyRef = useRef(false)
  const [busyName, setBusyName] = useState('')
  const [message, setMessage] = useState('')
  const actorFromParty = controlledCharacter
    ? [session?.player, ...(session?.companions || [])].find(char => char?.id === controlledCharacter.id)
    : session?.player
  const player = controlledCharacter ? { ...actorFromParty, ...controlledCharacter,
    equipment: controlledCharacter.equipment || actorFromParty?.equipment } : actorFromParty
  const generation = useRef(0)
  useEffect(() => {
    generation.current += 1
    busyRef.current = false
    setBusyName('')
    return () => { generation.current += 1 }
  }, [player?.id])
  const pendingCommand = useSyncExternalStore(subscribeCommands, () => charactersApi.pendingCommand?.(player?.id) || null)
  const useTargets = useMemo(() => {
    if (!player?.id) return []
    const seen = new Set([player.id])
    return [
      { id: player.id, name: player.name || '自己' },
      ...[session?.player, ...(session?.companions || [])].filter(member => {
        if (!member?.id || seen.has(member.id)) return false
        seen.add(member.id)
        return true
      }).map(member => ({ id: member.id, name: member.name })),
    ]
  }, [player?.id, player?.name, session?.player, session?.companions])
  const consumables = useMemo(() => {
    const gear = player?.equipment?.gear || []
    return stackInventoryItems(
      gear
        .map((item, index) => normalizeInventoryItem(item, 'gear', index))
        .filter(isUsableInventoryItem),
    )
  }, [player?.equipment])

  const weapons = (player?.equipment?.weapons || []).map((item, index) => ({ item, index })).filter(({ item }) => item?.name)
  const groundItems = combat?.ground_items || []
  if (!player?.id || (!consumables.length && !weapons.length && !getHeldCastingItems(player).length && !player.equipment?.shield?.holy_symbol && !groundItems.length && !message && !pendingCommand)) return null

  const actionUsed = Boolean(turnState?.action_used || turnState?.attacks_made)
  const waitingTurn = !isPlayerTurn
  const busy = Boolean(busyName)
  const disabledReason = disabled
    ? '正在结算或同步战斗'
    : actionUsed
      ? '本回合动作已使用'
      : waitingTurn
        ? '等待你的回合'
        : ''
  const statusReason = busy ? '正在使用物品' : disabledReason
  const controlsDisabled = disabled || actionUsed || waitingTurn || busy
  const objectCostsAction = Boolean(turnState?.object_interaction_used)
  const gripDisabled = disabled || waitingTurn || busy || Boolean(pendingCommand)
    || Boolean(turnState?.pending_attack && !turnState.pending_attack.used)
    || Boolean(turnState?.pending_spell && !turnState.pending_spell.used)
    || Boolean(turnState?.pending_smite && !turnState.pending_smite.used)
  const equipmentDisabled = disabled || waitingTurn || busy || Boolean(pendingCommand) || (objectCostsAction && actionUsed)
  const handlePickup = async item => {
    if (equipmentDisabled || busyRef.current) return
    busyRef.current = true
    const activeGeneration = generation.current
    setBusyName(item.name)
    setMessage('')
    try {
      const payload = await charactersApi.pickupGroundItem(player.id, {
        ground_item_id: item.id, allow_action: objectCostsAction,
        combat_id: combat?.combat_id || combat?.id, expected_turn_token: getCombatTurnToken(combat),
      })
      if (activeGeneration !== generation.current) return
      if (onRefresh) await onRefresh({ throwOnError: true, scheduleAi: false })
      else onSessionChange?.(mergeConsumableUseResult(session, payload))
      if (activeGeneration === generation.current) setMessage(payload.narration || '已拾起物品')
    } catch (error) {
      if (activeGeneration === generation.current) onError?.(error.message || '拾取结果待确认，请恢复原请求')
    } finally {
      if (activeGeneration === generation.current) { busyRef.current = false; setBusyName('') }
    }
  }
  const handleHeldItem = async (item, index, gripSelection = null, category = 'weapon', holySelection = null) => {
    if ((gripSelection ? gripDisabled : equipmentDisabled) || busyRef.current) return
    busyRef.current = true
    const activeGeneration = generation.current
    const itemName = typeof item === 'string' ? item : item.name
    setBusyName(itemName)
    setMessage('')
    try {
      const payload = holySelection ? await charactersApi.changeHolySymbol(player.id, {
        ...holySelection, allow_action: objectCostsAction,
        combat_id: combat?.combat_id || combat?.id, expected_turn_token: getCombatTurnToken(combat),
      }) : gripSelection ? await charactersApi.changeWeaponGrip(player.id, {
        ...gripSelection, combat_id: combat?.combat_id || combat?.id, expected_turn_token: getCombatTurnToken(combat),
      }) : await charactersApi.changeHeldItem(player.id, {
        item_name: itemName, item_index: index, item_category: category, item_snapshot: item,
        held: !(category === 'gear' ? item.held : item.equipped), allow_action: objectCostsAction,
        combat_id: combat?.combat_id || combat?.id, expected_turn_token: getCombatTurnToken(combat),
      })
      if (activeGeneration !== generation.current) return
      if (onRefresh) await onRefresh({ throwOnError: true, scheduleAi: false })
      else onSessionChange?.(mergeConsumableUseResult(session, payload))
      if (activeGeneration === generation.current) setMessage(payload.narration || '手持装备已更新')
    } catch (error) {
      if (activeGeneration === generation.current) onError?.(error.message || '装备操作结果待确认，请刷新后恢复原请求')
    } finally {
      if (activeGeneration === generation.current) {
        busyRef.current = false
        setBusyName('')
      }
    }
  }
  const formatQuickLabel = (item) => {
    const label = getInventoryItemLabel(item)
    if (item.uses != null) return `${label} (${item.uses})`
    return `${label}${item.quantity > 1 ? ` x${item.quantity}` : ''}`
  }

  const handleUseConsumable = async (item, targetCharacterId = null) => {
    if (controlsDisabled || busyRef.current) return
    busyRef.current = true
    const activeGeneration = generation.current
    setBusyName(item.name)
    setMessage('')
    try {
      const payload = await charactersApi.useItem(player.id, item.name, {
        session_id: session?.session_id,
        use_in_combat: true,
        ...(combat ? { combat_id: combat.combat_id || combat.id, expected_turn_token: getCombatTurnToken(combat) } : {}),
        ...(targetCharacterId ? { target_character_id: targetCharacterId } : {}),
      })
      if (activeGeneration !== generation.current) return
      if (onRefresh) await onRefresh({ throwOnError: true, scheduleAi: true })
      else {
        onSessionChange?.(mergeConsumableUseResult(session, payload))
        if (payload.turn_state) onTurnStateChange?.(payload.turn_state)
      }
      setMessage(getInventoryUseSuccessText(item, payload))
    } catch (e) {
      if (activeGeneration === generation.current) onError?.(e.message || '使用物品失败')
    } finally {
      if (activeGeneration === generation.current) {
        busyRef.current = false
        setBusyName('')
      }
    }
  }

  return (
    <section
      className="combat-quick-inventory"
      aria-label="战斗快捷物品"
      aria-busy={busy ? 'true' : 'false'}
    >
      <CharacterCommandRecovery characterId={player.id} onRecovered={async payload => {
        if (onRefresh) await onRefresh({ throwOnError: true, scheduleAi: true })
        else onSessionChange?.(mergeConsumableUseResult(session, payload))
        onError?.('')
        setMessage('操作结果已确认')
      }} onError={onError} />
      <div className="combat-quick-inventory-title">
        快捷物品
      </div>
      {weapons.length > 0 && <details className="combat-held-equipment">
        <summary>手持武器 · {weapons.filter(({ item }) => item.equipped).map(({ item }) => item.zh || item.name).join('、') || '未持武器'}</summary>
        <p className="combat-quick-inventory-hint">{objectCostsAction ? '免费物品交互已使用，下一次拿出或收起需要一个动作。' : '本回合可免费拿出或收起一件物品。'}徒手攻击为 1＋力量调整值。</p>
        <div className="combat-quick-inventory-list" role="list" aria-label="战斗武器整理">
          {weapons.map(({ item, index }) => <button type="button" key={item.instance_id || `${index}:${item.name}`}
            className="btn-ghost combat-quick-inventory-action" disabled={equipmentDisabled}
            onClick={() => handleHeldItem(item, index)}>
            {item.equipped ? '收起' : '拿出'} {item.zh || item.name}（{objectCostsAction ? '动作' : '免费交互'}）
          </button>)}
        </div>
      </details>}
      <WeaponGripControls character={player} disabled={gripDisabled}
        onChange={selection => handleHeldItem(selection.item_snapshot, selection.item_index, selection)} />
      <HeldCastingItems character={player} disabled={equipmentDisabled}
        actionCost={objectCostsAction ? 'action' : 'interaction'}
        inCombat
        onChange={selection => handleHeldItem(selection.item_snapshot, selection.item_index, null, 'gear')}
        onHolySymbolChange={selection => handleHeldItem(selection.item_snapshot, selection.item_index, null, 'gear', selection)} />
      {groundItems.length > 0 && <details className="combat-held-equipment" open>
        <summary>地面物品 · {groundItems.length}</summary>
        <p className="combat-quick-inventory-hint">需要一只空手，并在物品5尺内。{objectCostsAction ? '本次拾取需要一个动作。' : '本回合可免费拾取一件物品。'}</p>
        <div className="combat-quick-inventory-list" role="list" aria-label="可见地面物品">
          {groundItems.map(item => {
            const origin = combat?.entity_positions?.[player.id]
            const distance = origin && item.position ? Math.max(Math.abs(origin.x - item.position.x), Math.abs(origin.y - item.position.y)) * 5 : null
            return <button type="button" key={item.id} className="btn-ghost combat-quick-inventory-action"
              disabled={equipmentDisabled || distance == null || distance > 5}
              onClick={() => handlePickup(item)}>
              拾取 {item.name}（{distance == null ? '距离未知' : `${distance}尺`} · {objectCostsAction ? '动作' : '免费交互'}）
            </button>
          })}
        </div>
      </details>}
      {consumables.length > 0 && (
        <div className="combat-quick-inventory-list" role="list" aria-label="可用快捷物品">
          {consumables.slice(0, 4).map(item => {
            const label = getInventoryItemLabel(item)
            const quickLabel = formatQuickLabel(item)
            const useProfile = getInventoryUseProfile(item)
            if (useProfile.requiresTarget) {
              return (
                <div
                  key={item.key}
                  className="combat-quick-inventory-item"
                  role="listitem"
                  aria-label={`快捷物品 ${quickLabel}`}
                >
                  <select
                    className="combat-quick-inventory-select"
                    aria-label={`用于 ${label}`}
                    disabled={controlsDisabled}
                    title={statusReason || `用于 ${label}`}
                    defaultValue=""
                    onChange={(event) => {
                      const targetId = event.target.value
                      event.target.value = ''
                      if (targetId) handleUseConsumable(item, targetId)
                    }}
                  >
                    <option value="">{quickLabel}</option>
                    {useTargets.map(target => (
                      <option key={target.id} value={target.id}>{target.name}</option>
                    ))}
                  </select>
                </div>
              )
            }
            return (
              <div
                key={item.key}
                className="combat-quick-inventory-item"
                role="listitem"
                aria-label={`快捷物品 ${quickLabel}`}
              >
                <button
                  type="button"
                  className="btn-ghost combat-quick-inventory-action"
                  disabled={controlsDisabled}
                  onClick={() => handleUseConsumable(item)}
                  aria-label={`使用 ${label}`}
                  title={statusReason || `使用 ${label}`}
                >
                  {quickLabel}
                </button>
              </div>
            )
          })}
        </div>
      )}
      {(statusReason || message) && (
        <div className="combat-quick-inventory-status" role="status" aria-live="polite">
          {statusReason && consumables.length > 0 && (
            <div className="combat-quick-inventory-hint">{statusReason}</div>
          )}
          {message && <div className="combat-quick-inventory-message">{message}</div>}
        </div>
      )}
    </section>
  )
}
