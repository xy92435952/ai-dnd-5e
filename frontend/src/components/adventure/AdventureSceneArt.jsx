import { useState } from 'react'

export default function AdventureSceneArt({ art }) {
  const [failed, setFailed] = useState(false)
  if (failed || !art?.id) return null
  return <div className="adventure-scene-art" aria-hidden="true" data-tone={art.tone}>
    <img src={art.src} srcSet={art.srcSet} sizes="(max-width: 800px) 100vw, (max-width: 1600px) calc(100vw - 48px), 1472px"
      alt="" width="1280" height="720" decoding="async" onError={() => setFailed(true)} />
    <div className="adventure-scene-tint" />
  </div>
}
