import { useEffect, useRef, useState, useCallback } from 'react'
import { TableReactions } from './adventure/MultiplayerDiceCeremony'
import { useGameStore } from '../store/gameStore'
import {
  animateServerDice,
  clearDiceBox,
  completePendingDiceRoll,
  getPendingRollConfig,
} from '../utils/diceRoller'

/**
 * 3D 骰子动画覆盖层 — @3d-dice/dice-box (Fantastic Dice)
 *
 * 探索检定展示服务端已结算的结果，不在展示阶段重新随机。
 * 旧战斗流程仍使用 dicePrompt 驱动物理投掷，后续迁移至统一结算。
 */

// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
// React 组件
// ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

export default function DiceRollerOverlay({ check, sessionId, myUserId, onUpdate }) {
  const { diceRoll, dicePrompt, hideDice, hideDicePrompt, combatActive } = useGameStore()
  const [visible, setVisible] = useState(false)
  const [phase, setPhase] = useState('idle')  // 'idle' | 'waiting' | 'rolling' | 'result'
  const [rollResult, setRollResult] = useState(null)
  const hideTimerRef = useRef(null)
  const animIdRef = useRef(0)

  const dismiss = useCallback(() => {
    clearTimeout(hideTimerRef.current)
    hideTimerRef.current = null
    clearDiceBox()
    setVisible(false)
    setPhase('idle')
    setRollResult(null)
    hideDice()
    hideDicePrompt()
  }, [hideDice, hideDicePrompt])

  // ── 阶段1：等待玩家点击投掷 ──
  useEffect(() => {
    if (!dicePrompt) return
    // 取消任何正在进行的 dismiss 定时器
    clearTimeout(hideTimerRef.current)
    clearDiceBox()
    setVisible(true)
    setPhase('waiting')
    setRollResult(null)
  }, [dicePrompt])

  // ── 阶段3：显示结果覆盖层 ──
  useEffect(() => {
    if (!diceRoll) return
    const myId = ++animIdRef.current
    // 取消之前的 dismiss 定时器
    clearTimeout(hideTimerRef.current)
    setVisible(true)
    setPhase('result')
    setRollResult(diceRoll)

    const stop = diceRoll.checkId ? animateServerDice(diceRoll) : null
    hideTimerRef.current = setTimeout(() => {
      if (animIdRef.current === myId) dismiss()
    }, diceRoll.checkId ? 5500 : 3500)

    return () => {
      clearTimeout(hideTimerRef.current)
      stop?.()
    }
  }, [diceRoll, dismiss])

  // ── 点击投掷处理 ──
  const handleThrow = async () => {
    if (phase !== 'waiting') return

    const currentPrompt = getPendingRollConfig(dicePrompt)
    if (!currentPrompt) return

    setPhase('rolling')
    hideDicePrompt()
    await completePendingDiceRoll(currentPrompt)
  }

  // 展示数据
  const promptData = dicePrompt || {}
  const resultData = rollResult || diceRoll || {}
  const table = Boolean(resultData.checkId && resultData.checkId === check?.check_id)
  const faces = resultData.faces || promptData.faces || 20
  const result = resultData.result || resultData.total || 0
  const label = resultData.label || ''
  const count = promptData.count || 1
  const criticalOutcomes = resultData.checkType !== 'ability' || resultData.criticalOutcomes
  const isCrit = criticalOutcomes && faces === 20 && result === 20
  const isFumble = criticalOutcomes && faces === 20 && result === 1
  const numColor = isCrit ? '#22c55e' : isFumble ? '#ef4444' : combatActive ? '#f87171' : '#f5e280'

  return (
    <>
      {/* 持久化 3D 容器 */}
      <div
        id="dice-roller-persistent"
        className="dice-roller-persistent"
        data-visible={visible}
        data-table={table}
      />

      {/* 覆盖层 UI */}
      {visible && (
        <div
          className="dice-overlay-shell"
          data-table={table}
          data-phase={phase}
          data-combat={combatActive}
          onClick={phase === 'result' ? dismiss : undefined}
        >
          {/* 3D 区域 */}
          <div
            className="dice-surface"
            data-phase={phase}
            onClick={e => e.stopPropagation()}
          />

          {/* ── 等待点击投掷 ── */}
          {phase === 'waiting' && (
            <div className="dice-throw-panel">
              <button
                className="dice-throw-button"
                data-combat={combatActive}
                onClick={handleThrow}
              >
                🎲 投掷 {count > 1 ? `${count}` : ''}d{promptData.faces || 20}
              </button>
              <p className="dice-throw-helper" data-combat={combatActive}>
                点击按钮投出骰子
              </p>
            </div>
          )}

          {/* ── 正在投掷 ── */}
          {phase === 'rolling' && (
            <p className="dice-rolling-copy" data-combat={combatActive}>
              骰子飞出...
            </p>
          )}

          {/* ── 结果显示 ── */}
          {phase === 'result' && result > 0 && (
            <div
              className="dice-result-stack"
              style={{ '--dice-result-color': numColor }}
            >
              <p className="dice-result-number">{result}</p>
              {label && (
                <p className="dice-result-label" data-combat={combatActive}>
                  {label}
                </p>
              )}
              {(isCrit || isFumble) && (
                <div
                  className="dice-result-badge"
                  data-outcome={isCrit ? 'crit' : 'fumble'}
                >
                  <p className="dice-result-badge-text">
                    {isCrit ? '⚡ 大成功！' : '💀 大失败！'}
                  </p>
                </div>
              )}
              {table && <>
                <span className="dice-table-assist">
                  {resultData.otherRoll != null && `另一枚 d20 · ${resultData.otherRoll} · `}
                  {resultData.helperName && `🤝 ${resultData.helperName} 协助`}
                </span>
                <TableReactions {...{ check, sessionId, myUserId, onUpdate }} />
              </>}
              <p className="dice-result-dismiss-hint" data-combat={combatActive}>点击任意处关闭</p>
            </div>
          )}
        </div>
      )}
    </>
  )
}
