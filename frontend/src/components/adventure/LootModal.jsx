import { useEffect, useMemo, useState } from 'react'
import Overlay from './Overlay'
import { ScrollIcon } from '../Icons'
import { gameApi } from '../../api/client'
import { visibleLootItems } from '../../utils/lootPresentation'

function lootMeta(item) {
  const parts = []
  if (item?.category) parts.push(({gold:'金币',gear:'物品',weapon:'武器',armor:'护甲',magic_item:'魔法物品'})[item.category] || item.category)
  if (item?.rarity) parts.push(item.rarity)
  if (item?.amount != null && item.category === 'gold') parts.push(`${item.amount} gp`)
  if (item?.cost != null) parts.push(`价值 ${item.cost} gp`)
  const winner = Array.isArray(item?.roll_allocations)
    ? item.roll_allocations.find(allocation => allocation?.winner)
    : null
  if (winner) parts.push(`${winner.character_name || 'Winner'} d20 ${winner.d20}`)
  return parts
}

function statusLabel(item) {
  if (item?.status !== 'claimed') return '待领取'
  if (item?.claim_mode === 'split_party') return '已均分给队伍'
  if (item?.claim_mode === 'party_stash') return '已放入队伍共享物品'
  if (item?.claim_mode === 'roll_party') {
    return item?.claimed_by_name ? `掷骰分配给 ${item.claimed_by_name}` : '已掷骰分配'
  }
  return item?.claimed_by_name ? `已由 ${item.claimed_by_name} 领取` : '已领取'
}

function claimHint(item) {
  if (item?.status === 'claimed') return '分配已完成，不会重复发放。'
  if (item?.category === 'gold') return '可以由当前角色领取，或全队均分。'
  return '可以由当前角色领取、放入队伍共享物品，或掷骰决定归属。'
}

function LootRow({ item, disabled, disabledReason = '', claiming, onClaim }) {
  const claimed = item.status === 'claimed'
  const meta = lootMeta(item)
  const canSplit = item.category === 'gold' && Number(item.amount || 0) > 0
  const canDistribute = item.category !== 'gold'
  const actionTitle = disabled ? disabledReason : undefined
  const lootName = item.name || 'loot'
  const categoryClass = item.category ? `loot-row--${item.category}` : 'loot-row--uncategorized'

  return (
    <article className={`loot-row ${categoryClass} ${claimed ? 'claimed' : ''}`}>
      <div className="loot-row-main">
        <div className="loot-row-title">
          <strong>{item.name || 'Unknown reward'}</strong>
          <span>{statusLabel(item)}</span>
        </div>
        {item.description && <p>{item.description}</p>}
        {meta.length > 0 && (
          <div className="loot-row-meta">
            {meta.map(part => <span key={part}>{part}</span>)}
          </div>
        )}
        <p className="loot-row-hint">{claimHint(item)}</p>
      </div>
      <div className="loot-row-actions" role="group" aria-label={`报酬分配：${lootName}`}>
        <button
          className="btn-fantasy loot-claim-button"
          disabled={disabled || claimed || claiming}
          title={actionTitle}
          aria-label={`领取 ${lootName}`}
          onClick={() => onClaim(item, 'claim')}
        >
          {claiming ? '领取中…' : claimed ? '已领取' : '自己领取'}
        </button>
        {canSplit && (
          <button
            className="btn-fantasy loot-claim-button"
            disabled={disabled || claimed || claiming}
            title={actionTitle}
            aria-label={`均分 ${lootName}`}
            onClick={() => onClaim(item, 'split_party')}
          >
            {claiming ? '分配中…' : '全队均分'}
          </button>
        )}
        {canDistribute && (
          <>
            <button
              className="btn-fantasy loot-claim-button"
              disabled={disabled || claimed || claiming}
              title={actionTitle}
              aria-label={`共享 ${lootName}`}
              onClick={() => onClaim(item, 'party_stash')}
            >
              {claiming ? '分配中…' : '队伍共享'}
            </button>
            <button
              className="btn-fantasy loot-claim-button"
              disabled={disabled || claimed || claiming}
              title={actionTitle}
              aria-label={`掷骰分配 ${lootName}`}
              onClick={() => onClaim(item, 'roll_party')}
            >
              {claiming ? '掷骰中…' : '掷骰分配'}
            </button>
          </>
        )}
      </div>
    </article>
  )
}

export default function LootModal({
  sessionId,
  sessionRevision,
  player,
  disabled = false,
  disabledReason = '',
  onClaimed,
  onClose,
}) {
  const [lootPool, setLootPool] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [claimingId, setClaimingId] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    gameApi.getLoot(sessionId)
      .then(data => { if (alive) setLootPool(data || { items: [] }) })
      .catch(e => { if (alive) setError(e.message || '报酬载入失败，请重新打开。') })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [sessionId, sessionRevision])

  const items = useMemo(() => visibleLootItems(lootPool), [lootPool])
  const availableCount = items.filter(item => item.status !== 'claimed').length
  const claimedCount = items.length - availableCount
  const blockReason = disabledReason || '房间正在重新同步，请恢复连接后再分配战利品。'

  const handleClaim = async (item, claimMode = 'claim') => {
    if (disabled) {
      setError(blockReason)
      return
    }
    if (!player?.id) {
      setError('请先选择当前控制的角色。')
      return
    }
    setClaimingId(item.id)
    setError('')
    try {
      const result = claimMode === 'claim'
        ? await gameApi.claimLoot(sessionId, player.id, item.id)
        : await gameApi.claimLoot(sessionId, player.id, item.id, claimMode)
      setLootPool(result?.loot_pool || { items: [] })
      await onClaimed?.(result)
    } catch (e) {
      setError(e.message || '领取失败，请确认最新分配状态。')
      // Another player may have claimed it while this panel was open.
      try { setLootPool(await gameApi.getLoot(sessionId)) } catch { /* Keep the existing error and retry path. */ }
    } finally {
      setClaimingId('')
    }
  }

  return (
    <Overlay onClose={onClose}>
      <div className="loot-modal-head">
        <h3>
          <ScrollIcon size={18} color="var(--amber)" /> 战利品与报酬
        </h3>
        <button onClick={onClose} aria-label="关闭报酬">x</button>
      </div>

      <div className="loot-summary" aria-label="报酬汇总">
        <span><b>{availableCount}</b> 待分配</span>
        <span><b>{claimedCount}</b> 已领取</span>
      </div>

      {error && <p className="checkpoint-error">{error}</p>}

      {disabled && (
        <div role="status" className="multiplayer-sync-guard adventure-modal-sync-guard">
          <strong>同步暂停</strong>
          <span>{blockReason}</span>
        </div>
      )}

      <div className="loot-list" aria-label="已发现报酬" aria-live="polite">
        {loading ? (
          <p className="checkpoint-empty">正在整理报酬…</p>
        ) : items.length === 0 ? (
          <p className="checkpoint-empty">还没有发现可领取的报酬。人物的报酬承诺会在实际兑现后出现在这里。</p>
        ) : (
          items.map(item => (
            <LootRow
              key={item.id || item.name}
              item={item}
              disabled={disabled || !player?.id}
              disabledReason={disabled ? blockReason : '请先选择当前控制的角色。'}
              claiming={claimingId === item.id}
              onClaim={handleClaim}
            />
          ))
        )}
      </div>
    </Overlay>
  )
}
