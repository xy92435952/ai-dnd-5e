import { useState } from 'react'
import usePortraitUrl from '../hooks/usePortraitUrl'
import { portraitCrop, portraitCropStyle } from '../utils/characterArt'
import EntityMedallion from './EntityMedallion'
import '../styles/character-art.css'

export default function CharacterPortrait({ entity, cropped = false, className = '' }) {
  const src = usePortraitUrl(entity)
  const [failed, setFailed] = useState(null)
  return <div className={`character-portrait ${cropped ? 'cropped' : ''} ${className}`}>
    {src && failed !== src
      ? <img src={src} alt={cropped ? '头像裁切预览' : `${entity.name || '角色'}的立绘`} style={cropped ? portraitCropStyle(portraitCrop(entity)) : undefined} onError={() => setFailed(src)} />
      : <EntityMedallion entity={{ ...entity, portrait: { source: 'emblem' } }} size="xl" />}
  </div>
}
