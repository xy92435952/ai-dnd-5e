import { useState } from 'react'
import SessionChronicleModal from '../SessionChronicleModal'
import { formatThrownRecoverySummary } from '../../utils/thrownRecovery'

export default function CombatOutcomeOverlay({
  combatOver,
  sessionId,
  encounterResult,
  resultLoading = false,
  resultError = '',
  onRetryResult,
  onReturn,
  recoverableThrownWeapons = [],
  recoveredThrownWeapons = [],
  isRecoveringThrownWeapons = false,
  onRecoverThrownWeapons = null,
  recoveryError = '',
}) {
  const [chronicleOpen, setChronicleOpen] = useState(false)
  if (!combatOver) return null

  const isVictory = combatOver === 'victory'
  const success = isVictory || combatOver === 'objective_success'
  const title = ({ victory: '战斗胜利', objective_success: '目标达成',
    objective_failed: '目标未完成', ended: '遭遇已结束' })[combatOver] || '全队阵亡'
  const recoverableSummary = formatThrownRecoverySummary(recoverableThrownWeapons)
  const recoveredSummary = formatThrownRecoverySummary(recoveredThrownWeapons)
  const canRecoverThrownWeapons = (
    isVictory
    && recoverableThrownWeapons.length > 0
    && typeof onRecoverThrownWeapons === 'function'
  )
  const hasRecoveryPanel = isVictory && (canRecoverThrownWeapons || recoveredSummary || recoveryError)
  const titleId = 'combat-outcome-title'
  const recoveryPanelId = 'combat-outcome-recovery'

  return (
    <section
      className={`combat-outcome-overlay ${success ? 'victory' : 'defeat'}`}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      aria-describedby={hasRecoveryPanel ? recoveryPanelId : undefined}
    >
      <div className="combat-outcome-mark" aria-hidden="true">{success ? '成' : combatOver === 'defeat' ? '败' : '终'}</div>
      <div id={titleId} className="display-title combat-outcome-title">
        {title}
      </div>
      {encounterResult && <div className="encounter-result-summary">
        <strong>{encounterResult.title}</strong>
        <p>{encounterResult.summary}</p>
        {!!encounterResult.reward_ids?.length && <p>奖励已解锁，返回冒险后在战利品中领取。</p>}
      </div>}
      {!encounterResult && resultLoading && <p role="status">正在读取已保存的遭遇结果…</p>}
      {!encounterResult && resultError && <div role="status">
        <p>{resultError}</p>
        <button type="button" className="btn-secondary" disabled={resultLoading} onClick={onRetryResult}>
          重新读取结果
        </button>
      </div>}

      {hasRecoveryPanel && (
        <div
          id={recoveryPanelId}
          data-testid="thrown-recovery-panel"
          className="thrown-recovery-panel"
          role="region"
          aria-label="投掷武器回收"
        >
          {recoverableSummary && (
            <div className="thrown-recovery-row pending" role="status">
              可回收 {recoverableSummary}
            </div>
          )}
          {recoveredSummary && (
            <div className="thrown-recovery-row recovered" role="status">
              已回收 {recoveredSummary}
            </div>
          )}
          {recoveryError && (
            <div className="thrown-recovery-row error" role="alert">
              {recoveryError}
            </div>
          )}
          {canRecoverThrownWeapons && (
            <button
              type="button"
              onClick={onRecoverThrownWeapons}
              className="btn-secondary"
              disabled={isRecoveringThrownWeapons}
              aria-busy={isRecoveringThrownWeapons || undefined}
            >
              {isRecoveringThrownWeapons ? '回收中...' : '回收投掷武器'}
            </button>
          )}
        </div>
      )}

      {sessionId && <button type="button" className="btn-ghost" onClick={() => setChronicleOpen(true)}>
        📜 生成冒险编年史
      </button>}
      {chronicleOpen && <SessionChronicleModal key={sessionId} sessionId={sessionId} onClose={() => setChronicleOpen(false)} />}
      <button type="button" onClick={onReturn} className="btn-gold combat-outcome-return">
        返回冒险
      </button>
    </section>
  )
}
