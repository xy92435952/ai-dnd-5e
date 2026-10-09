// Canonical UI paths → downloadable, standalone SVG assets and sprite metadata.
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const directory = path.join(root, 'frontend/public/assets/token-kit-v1')
const marks = JSON.parse(await fs.readFile(path.join(root, 'frontend/src/data/tokenMarks.json'), 'utf8'))
await fs.mkdir(directory, { recursive: true })
for (const [key, mark] of Object.entries(marks)) {
  if (!/^[a-z]+$/.test(key) || !/^[A-Za-z0-9 .,\-]+$/.test(mark.path)) throw new Error('Invalid token mark')
  await fs.writeFile(path.join(directory, `${key}.svg`), `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="96" height="96" fill="none" stroke="#c4a46a" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><title>${mark.label}</title><path d="${mark.path}"/></svg>\n`)
}
await fs.writeFile(path.join(directory, 'manifest.json'), JSON.stringify({ version: 1, source: 'frontend/src/data/tokenMarks.json', kind: 'project-native SVG; no image generation', assets: Object.entries(marks).map(([id, mark]) => ({ id, label: mark.label, file: `${id}.svg` })) }, null, 2) + '\n')
await fs.copyFile(path.join(root, 'frontend/public/sprites/_INDEX.json'), path.join(root, 'frontend/src/data/spriteCatalog.json'))
console.log(`Exported ${Object.keys(marks).length} token marks and synchronized the sprite catalog.`)
