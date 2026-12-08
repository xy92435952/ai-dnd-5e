export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function filenameStem(name, fallback) {
  return name.replace(/[<>:"/\\|?*]/g, '_').trim().replace(/\.+$/, '').slice(0, 100) || fallback
}
