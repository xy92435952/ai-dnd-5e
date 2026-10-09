export default function SmitePrompt({ open, playerSpellSlots, onSmite, onCancel, isCrit = false, targetIsUndeadOrFiend = false, retryPending = false, busy = false, error }) {
  if (!open) return null

  const slotLabels = ['1st','2nd','3rd','4th','5th','6th','7th','8th','9th']
  const availableSlots = [1, 2, 3, 4, 5, 6, 7, 8, 9]
    .filter(level => ((playerSpellSlots || {})[slotLabels[level - 1]] || 0) > 0)
  const getDamageDice = (level) => `${(Math.min(level + 1, 5) + (targetIsUndeadOrFiend ? 1 : 0)) * (isCrit ? 2 : 1)}d8`

  return (
    <div className="smite-prompt-backdrop">
      <section
        className="smite-prompt-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="smite-prompt-title"
        aria-describedby="smite-prompt-description"
      >
        <h2 id="smite-prompt-title" className="smite-prompt-title">
          命中！是否使用神圣斩击？
        </h2>
        <p id="smite-prompt-description" className="smite-prompt-description">
          消耗 1 环法术位造成 +2d8 辐光伤害，每升一环 +1d8，基础上限 5d8。
          {targetIsUndeadOrFiend && ' 对亡灵或邪魔额外 +1d8。'}
          {isCrit && ' 本次重击：伤害骰数量翻倍。'}
        </p>
        {error && <p role="alert">{error}</p>}
        {retryPending && <div role="status">
          上次选择尚未确认，重试会取回相同结果。
          <button type="button" className="btn-gold" disabled={busy} onClick={() => onSmite()}>重试上次选择</button>
        </div>}
        {!retryPending && availableSlots.length > 0 && (
          <div className="smite-prompt-actions" role="list" aria-label="可用神圣斩击法术位">
            {availableSlots.map(level => {
              const slotLabel = `使用 ${level} 环法术位发动神圣斩击，额外 ${getDamageDice(level)} 辐光伤害`
              return (
                <div
                  key={level}
                  className="smite-prompt-action-item"
                  role="listitem"
                  aria-label={slotLabel}
                >
                  <button
                    type="button"
                    className="btn-gold smite-prompt-slot"
                    disabled={busy}
                    onClick={() => onSmite(level)}
                    aria-label={slotLabel}
                  >
                    <span>{level}环</span>
                    <span className="smite-prompt-dice">+{getDamageDice(level)}</span>
                  </button>
                </div>
              )
            })}
          </div>
        )}
        {!retryPending && availableSlots.length === 0 && (
          <div className="smite-prompt-status" role="status" aria-live="polite">
            没有可用法术位，无法发动神圣斩击。
          </div>
        )}
        <button type="button" className="btn-ghost smite-prompt-cancel" disabled={busy || retryPending} onClick={onCancel}>
          放弃本次斩击
        </button>
      </section>
    </div>
  )
}
