import * as THREE from 'three'

export function dioramaColor(value) {
  const color = new THREE.Color(value)
  return THREE.ColorManagement.legacyMode ? color.convertSRGBToLinear() : color
}

export function standard(color, { emissive, ...options } = {}) {
  return new THREE.MeshStandardMaterial({ color: color?.isColor ? color : dioramaColor(color), roughness: .89,
    ...options, ...(emissive ? { emissive: dioramaColor(emissive) } : {}) })
}

export function lanternGlass() {
  return standard('#ffe592', { emissive: '#ff700e', emissiveIntensity: 1.85 })
}
