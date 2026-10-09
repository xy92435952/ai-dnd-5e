import { useEffect, useState } from 'react'
import { charactersApi } from '../api/client'
import { portraitAsset } from '../utils/characterArt'

export default function usePortraitUrl(entity) {
  const asset = portraitAsset(entity)
  const upload = asset?.upload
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
  return asset?.path || (upload && loaded?.id === upload ? loaded.url : null)
}
