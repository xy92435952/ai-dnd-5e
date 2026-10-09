// Encode existing artwork for delivery; keep the original PNG files unchanged.
// Usage: node scripts/prepare_scene_web_assets.mjs [path-to-node_modules-containing-sharp] [scene-library-v2]
import fs from 'node:fs/promises'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { createHash } from 'node:crypto'

const require = createRequire(import.meta.url)
const sharp = process.argv[2] ? require(path.resolve(process.argv[2], 'sharp')) : require('sharp')
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const libraryName = process.argv[3] || 'scene-library-v1'
if (!/^scene-library-v\d+$/.test(libraryName)) throw new Error('Invalid scene library name')
const library = path.join(root, 'frontend/public/assets', libraryName)
const manifest = JSON.parse(await fs.readFile(path.join(library, 'manifest.json'), 'utf8'))
for (const asset of manifest.assets) {
  const original = await fs.readFile(path.join(library, asset.filename))
  const metadata = await sharp(original).metadata()
  Object.assign(asset, { width: metadata.width, height: metadata.height, bytes: original.length, sha256: createHash('sha256').update(original).digest('hex') })
  asset.web_variants = []
  for (const width of [640, 1280]) {
    const filename = `${asset.id}-${width}.webp`
    const result = await sharp(path.join(library, asset.filename)).resize({ width, withoutEnlargement: true }).webp({ quality: 78, effort: 6 }).toFile(path.join(library, filename))
    asset.web_variants.push({ filename, width: result.width, height: result.height, bytes: result.size, mime: 'image/webp', public_url: `/assets/${libraryName}/${filename}` })
  }
}
manifest.status = 'integrated-adventure-backdrop'
manifest.shared_rules.production_next_step = 'Adventure loads one matching WebP through srcset; PNG originals remain available in the asset gallery.'
await fs.writeFile(path.join(library, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n')
// The backend owns the catalog; browser copies are generated and parity-tested.
const catalog = await fs.readFile(path.join(root, 'backend/data/scene_art_catalog.json'))
await fs.writeFile(path.join(root, 'frontend/src/data/sceneArtCatalog.json'), catalog)
await fs.writeFile(path.join(root, 'frontend/public/assets/scene-art-catalog.json'), catalog)
console.log(JSON.stringify(manifest.assets.map(({ id, bytes, web_variants }) => ({ id, original_bytes: bytes, web_variants })), null, 2))
