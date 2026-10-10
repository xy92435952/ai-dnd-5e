import { useEffect, useState } from 'react'
import { charactersApi } from '../api/client'
import { portraitAsset } from '../utils/characterArt'
import { useModuleArtUrl } from './useModuleArtwork'

export default function usePortraitUrl(entity) {
  const asset = portraitAsset(entity)
  const upload = asset?.upload
  const moduleUrl = useModuleArtUrl(asset?.moduleAsset, asset?.sessionId)
  const [loaded, setLoaded] = useState(null)
  useEffect(() => {
    if (!upload) return
    let cancelled = false
    let objectUrl
    charactersApi.portraitBlob(upload).then(blob => {
      if (cancelled) return
      objectUrl = URL.createObjectURL(blob)
      setLoaded({ id: upload, url: objectUrl })
    }).catch(() => {})
    return () => { cancelled = true; if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [upload])
  return moduleUrl || asset?.path || (upload && loaded?.id === upload ? loaded.url : null)
}
