import { useState } from 'react'
import { Crest } from './Crests'
import TokenMark from './TokenMark'
import { entityVisual } from '../utils/entityVisual'
import usePortraitUrl from '../hooks/usePortraitUrl'
import { portraitCrop, portraitCropStyle } from '../utils/characterArt'
import '../styles/entity-art.css'

// Decorative: the surrounding card/button owns the accessible name and state.
export default function EntityMedallion({ entity, size = 'md', wounded = false, lifeState = 'alive', active = false, showLifeMarker = true, className = '' }) {
  const visual = entityVisual(entity)
  const portraitUrl = usePortraitUrl(entity)
  const [failedPortrait, setFailedPortrait] = useState(null)
  const [failedSprite, setFailedSprite] = useState(null)
  const sprite = entity?.is_enemy && visual.sprite !== failedSprite ? visual.sprite : null
  return <span aria-hidden="true" className={`entity-medallion portrait-${visual.crest} entity-medallion-${size} ${className}`}
    data-crest={visual.crest} data-side={entity?.is_enemy ? 'enemy' : 'ally'} data-life={lifeState} data-active={active} data-wounded={wounded}>
    <span className="entity-medallion-face">
      {portraitUrl && failedPortrait !== portraitUrl
        ? <img className="entity-portrait-image" src={portraitUrl} alt="" style={portraitCropStyle(portraitCrop(entity))} onError={() => setFailedPortrait(portraitUrl)} />
        : sprite ? <img src={`/sprites/${sprite}.png`} alt="" width="32" height="48" onError={() => setFailedSprite(sprite)} /> : Crest[visual.crest] || Crest.unknown}
    </span>
    <span className="entity-medallion-rivet" />
    {showLifeMarker && lifeState !== 'alive' && <span className="entity-medallion-life"><TokenMark kind={lifeState} /></span>}
  </span>
}
