import { useState } from 'react'
import EntityMedallion from '../EntityMedallion'
import BrassCrisisWatch from './BrassCrisisWatch'
import AdventureSceneArt from './AdventureSceneArt'
import { characterHealth, characterIdentity, getAdventureSceneArt } from '../../utils/adventurePresentation'
import { useModuleArtUrl } from '../../hooks/useModuleArtwork'

export default function AdventureSituation({ session, quest, scene, actor, controllers = {}, pendingCheck, generatedArt }) {
  const [artHidden, setArtHidden] = useState(() => {
    try { return localStorage.getItem('adventure-art-hidden') === 'true' } catch { return false }
  })
  const world = session?.game_state?.gameplay?.world
  const milestones = session?.game_state?.gameplay?.progression?.milestones || []
  const milestone = milestones.find(item => !item.achieved) || milestones.at(-1)
  const completed = quest ? quest.status === 'completed' : milestone?.achieved
  const title = quest?.quest || milestone?.title || '探索眼前的线索'
  const next = completed ? quest?.outcome || '目标已达成，可以整理收获或选择新的方向。'
    : quest?.next_step || '观察环境、与人物交谈，或提出你自己的行动。'
  const baseArt = getAdventureSceneArt(scene, session?.current_scene, session?.game_state?.location_graph)
  const matchingArt = generatedArt?.location === baseArt.location ? generatedArt : null
  const generatedUrl = useModuleArtUrl(matchingArt?.asset_id, matchingArt?.session_id)
  const art = generatedUrl ? { ...baseArt, id: matchingArt.asset_id, src: generatedUrl, srcSet: undefined } : baseArt
  const health = characterHealth(actor)
  return <section className="adventure-situation" aria-label="当前处境与目标" data-danger={art.danger} data-completed={Boolean(completed)}>
    {art.id && !artHidden && <AdventureSceneArt key={art.id} art={art} />}
    <div className="adventure-situation-main">
      <div className="adventure-situation-meta"><span>{art.location || '冒险途中'}</span>
        <BrassCrisisWatch watch={session?.game_state?.gameplay?.crisis_watch} clock={world?.clock} scene={scene} quest={quest} />
        {scene?.tension && <span>{scene.tension}</span>}
      </div>
      <span className="adventure-chapter-label">{completed ? '目标已达成' : '当前篇章'}</span>
      <h1>{completed ? '✓ ' : ''}{title}</h1>
      <p>{next}</p>
      {!completed && quest?.failure_consequence && <p className="adventure-situation-risk">已知风险：{quest.failure_consequence}</p>}
    </div>
    <div className="adventure-actor-summary">
      <span className="adventure-actor-heading">当前行动角色</span>
      <div className="adventure-actor-identity"><EntityMedallion entity={actor} size="sm" wounded={Boolean(actor) && health.percent < 34} />
        <div><strong>{actor?.name || '尚未选择'}</strong><span>{characterIdentity(actor)}</span></div>
      </div>
      <span className="adventure-controller-tag">{!actor ? '等待选择角色' : controllers[actor.id]?.kind === 'ai' ? 'AI 托管 · 由获授权玩家驱动' : '真人控制'}</span>
      {actor && <div className="adventure-actor-health"><span>HP {health.current}/{health.max}</span>
        <div className="adventure-health-track" aria-hidden="true" data-low={health.percent < 34}><i style={{ width: `${health.percent}%` }} /></div></div>}
      {pendingCheck && <span className="adventure-decision-tag">{pendingCheck.phase === 'resolved' ? '检定已保存 · 等待后果' : '等待检定决定'}</span>}
      {art.id && <button className="adventure-art-toggle" type="button" aria-pressed={!artHidden} onClick={() => {
        const nextHidden = !artHidden
        setArtHidden(nextHidden)
        try { localStorage.setItem('adventure-art-hidden', String(nextHidden)) } catch { /* Local display preference is optional. */ }
      }}>{artHidden ? '显示场景插画' : '隐藏场景插画'}</button>}
    </div>
  </section>
}
