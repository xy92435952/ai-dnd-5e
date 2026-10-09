import React from 'react'

export default function CharacterCreateStepPartyPartySize({ partySize, setPartySize, disabled = false }) {
  return (
    <section className="companions-party-size" aria-label="Party size">
      <span className="companions-party-size-label">队伍人数</span>
      <div className="companions-party-size-options" role="group" aria-label="Party size options">
        {[1, 2, 3, 4].map(n => (
          <button
            key={n}
            type="button"
            className={`${partySize === n ? 'btn-gold' : 'btn-ghost'} companions-party-size-button`}
            data-selected={partySize === n ? 'true' : 'false'}
            aria-pressed={partySize === n}
            disabled={disabled}
            onClick={() => setPartySize(n)}
          >
            {n} 人
          </button>
        ))}
      </div>
      <p>人数包含你的角色；选择 1 人即可独自冒险。</p>
    </section>
  )
}
