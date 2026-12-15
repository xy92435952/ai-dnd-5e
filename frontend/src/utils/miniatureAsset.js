import { charactersApi } from '../api/client'
import { readModel } from './miniatureModels'

export async function loadMiniatureAsset(assetId, signal) {
  const data = await charactersApi.miniatureBytes(assetId, signal)
  signal.throwIfAborted()
  return readModel({ name: 'miniature.glb', size: data.byteLength, arrayBuffer: async () => data })
}
