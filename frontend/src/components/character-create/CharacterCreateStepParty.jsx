import React from 'react'
import CharacterCreateStepPartyHeroPreview from './CharacterCreateStepPartyHeroPreview'
import CharacterCreateStepPartyPartySize from './CharacterCreateStepPartyPartySize'
import CharacterCreateStepPartyCompanions from './CharacterCreateStepPartyCompanions'

export default function CharacterCreateStepParty({ ctx }) {
  const {
    form,
    finalScores,
    partySize,
    setPartySize,
    companions,
    generatingParty,
    error,
    handleGenerateParty,
    playerCharacter,
  } = ctx

  return (
    <div className="step-pane">
      <div className="step-title">✧ 终章 · 同伴相逢 ✧</div>
      <div className="step-sub">选择独自冒险，或让 AI 队友与你同行。模组推荐 {ctx.module?.recommended_party_size || 4} 人。</div>
      <CharacterCreateStepPartyHeroPreview
        form={form}
        finalScores={finalScores}
        playerCharacter={playerCharacter}
      />

      <CharacterCreateStepPartyPartySize
        partySize={partySize}
        setPartySize={setPartySize}
        disabled={generatingParty}
      />

      {partySize === 1 ? <p role="status">你将独自冒险，由 AI 地下城主主持游戏。</p> : <>
      <div className="companions-title">
        <span className="orn">❦</span>
        <span className="t">你的队友</span>
        <span className="orn">❦</span>
      </div>

      <CharacterCreateStepPartyCompanions
        companions={companions}
        generatingParty={generatingParty}
        handleGenerateParty={handleGenerateParty}
        error={error}
      />

      {!generatingParty && companions.length !== partySize - 1 && (
        <p className="create-step-guidance party-step-hint" role="status">
          当前选择了 {partySize} 人队伍：请先点击上方「生成 AI 队友」，或切换为「1 人」独自冒险后继续。
        </p>
      )}
      </>}
    </div>
  )
}
