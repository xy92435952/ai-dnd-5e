import * as T from 'three'
import { dioramaColor } from './dioramaTerrain'
import { disposeDioramaObject } from './dioramaMiniatures'

export const finishes = {
  paint: ['原彩手涂', null], brass: ['暗金古铜', '#bc793f', .72, .395],
  basalt: ['黑曜石鎏金', '#272338', .55, .285], ivory: ['旧化象牙石膏', '#f2debe', .085, .68],
}
const original = new WeakMap()

export function applyFinish(root, name) {
  const [, color, metalness, roughness] = finishes[name]
  const painted = new Set()
  root.traverse(obj => {
    if (!obj.isMesh) return
    for (const mat of [].concat(obj.material)) {
      if (painted.has(mat)) continue
      painted.add(mat)
      if (!original.has(mat)) original.set(mat, {
        color: mat.color.clone(), map: mat.map, metalness: mat.metalness, roughness: mat.roughness,
        emissiveIntensity: mat.emissiveIntensity, vertexColors: mat.vertexColors,
        metalnessMap: mat.metalnessMap, roughnessMap: mat.roughnessMap,
      })
      const base = original.get(mat)
      Object.assign(mat, base, { color: base.color.clone() })
      if (color) {
        mat.metalness = metalness
        mat.roughness = roughness
        mat.metalnessMap = mat.roughnessMap = null
        const gilt = name === 'basalt' && (mat.name === 'gilt' || (base.color.r > base.color.b * 1.8 && base.color.g > base.color.b * 1.4))
        mat.color.copy(dioramaColor(gilt ? '#ffbf55' : color))
        if (gilt) mat.metalness = .81
        const luminance = base.color.r * .3 + base.color.g * .59 + base.color.b * .11
        if (name === 'brass') mat.color.multiplyScalar(.59 + .79 * Math.sqrt(luminance))
        if (name === 'ivory') mat.color.multiplyScalar(.73 + .32 * Math.sqrt(luminance))
        mat.map = null
        mat.vertexColors = false
        mat.emissiveIntensity = 0
      }
      mat.needsUpdate = true
    }
  })
}

export function disposeModel(root) {
  applyFinish(root, 'paint') // restore texture references before freeing them
  const resources = new Set()
  root.traverse(o => {
    if (o.skeleton) resources.add(o.skeleton)
    for (const mat of [].concat(o.material || [])) {
      for (const texture of Object.values(mat)) {
        if (texture?.isTexture && texture.image?.close) resources.add(texture.image)
      }
    }
  })
  for (const resource of resources) {
    if (resource.close) resource.close()
    else resource.dispose()
  }
  disposeDioramaObject(root)
}

// A separate parent preserves the original transforms of individual meshes and bones.
export function fitMiniature(model, height = 1.68) {
  const bounds = new T.Box3().setFromObject(model, true)
  const size = bounds.getSize(new T.Vector3())
  const center = bounds.getCenter(new T.Vector3())
  const factor = Math.min(height / size.y, 1.44 / Math.max(size.x, size.z))
  if (bounds.isEmpty() || !Number.isFinite(factor) || factor <= 0 || !Number.isFinite(center.length())) {
    throw new Error('模型没有可用的立体网格')
  }
  const fitted = new T.Group()
  fitted.name = 'fitted-model'
  fitted.userData.modelHeight = size.y * factor
  const offset = new T.Group()
  offset.position.set(-center.x, -bounds.min.y, -center.z)
  offset.add(model)
  fitted.add(offset)
  fitted.scale.setScalar(factor)
  return fitted
}

export const MAX_GLB_BYTES = 8 * 1024 * 1024
export function inspectGlb(buffer) {
  if (buffer.byteLength > MAX_GLB_BYTES) throw new Error('模型过大，请选择不超过 8 MB 的 GLB')
  const view = new DataView(buffer)
  const word = i => view.getUint32(i, true)
  if (buffer.byteLength < 24 || word(0) !== 0x46546c67 || word(4) !== 2 || word(8) !== buffer.byteLength ||
      word(16) !== 0x4e4f534a || word(12) > buffer.byteLength - 20) throw new Error('请选择完整的 GLB 2.0 文件')
  const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, word(12))))
  if ([...doc.buffers || [], ...doc.images || []].some(obj => obj.uri != null)) {
    throw new Error('请将纹理和缓冲区嵌入 GLB，不支持外链资源')
  }
  if ((doc.extensionsRequired || []).some(key => /draco|meshopt|basisu/i.test(key))) {
    throw new Error('请导出未压缩的 GLB 模型')
  }
  const count = (doc.accessors || []).reduce((sum, a) => sum + (Number.isSafeInteger(a.count) && a.count >= 0 ? a.count : Infinity), 0)
  if (!doc.meshes?.length || count > 5000000 || doc.nodes?.length > 4096 || doc.images?.length > 32) {
    throw new Error('模型无网格或复杂度过高，请简化后重试')
  }
  return doc
}

export async function readModel(file) {
  if (!/\.glb$/i.test(file.name)) throw new Error('仅支持 .glb 格式')
  if (file.size > MAX_GLB_BYTES) throw new Error('请选择不超过 8 MB 的 GLB')
  const data = await file.arrayBuffer()
  inspectGlb(data)
  const { GLTFLoader } = await import('three/examples/jsm/loaders/GLTFLoader.js')
  const manager = new T.LoadingManager()
  manager.setURLModifier(url => {
    if (!url.startsWith('blob:')) throw new Error('已拦截模型的外部请求')
    return url
  })
  const { scene } = await new GLTFLoader(manager).parseAsync(data, '')
  try {
    const remove = []
    let triangles = 0
    scene.traverse(node => {
      if (node.isCamera || node.isLight || node.isPoints || node.isLine) remove.push(node)
      if (!node.isMesh) return
      const geometry = node.geometry
      triangles += (geometry.index || geometry.attributes.position).count / 3 * (node.count ?? 1)
      node.castShadow = node.receiveShadow = true
      if (!geometry.attributes.normal) geometry.computeVertexNormals()
    })
    if (!triangles || triangles > 400000) throw new Error('需要包含网格且不超过 40 万三角面的模型')
    remove.forEach(node => node.removeFromParent())
    return fitMiniature(scene)
  } catch (error) {
    disposeModel(scene)
    throw error
  }
}

export async function bakeModel(root) {
  const { GLTFExporter } = await import('three/examples/jsm/exporters/GLTFExporter.js')
  return new GLTFExporter().parseAsync(root, { binary: true, maxTextureSize: 2048 })
}

export async function exportModel(root, name) {
  const data = await bakeModel(root)
  const url = URL.createObjectURL(new Blob([data], { type: 'model/gltf-binary' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name + '.glb'
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
