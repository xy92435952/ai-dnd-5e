(() => {
  const assets = {
    'woodland-v1': { name: '林地', number: '01 / 03', copy: '树冠、苔藓与层叠的林间纵深。', usage: '适合温带林地；不强行匹配沙漠、雪原或异界。', alt: '林地：苔藓树干、林间空地与远处树冠' },
    'settlement-v1': { name: '聚落', number: '02 / 03', copy: '石木建筑与安静的街巷。', usage: '适合石木村镇；画中的井与拱门不自动成为互动对象。', alt: '聚落：石木房屋围绕开阔的铺石广场' },
    'stone-interior-v1': { name: '石砌厅堂', number: '03 / 03', copy: '旧石拱廊与柔和的天光。', usage: '适合公开可见的厅堂、拱廊与遗迹；不作为洞穴的通用底图。', alt: '石砌厅堂：空旷的石柱拱廊与磨损的地面' },
    unknown: { name: '未知地点', number: '— / 03', copy: '让叙事先带路。', usage: '没有匹配素材时使用中性背景，不根据未知信息猜测景物。', alt: '' },
  }
  const scene = document.getElementById('scene')
  const sceneImage = document.getElementById('scene-image')
  const toneNames = { day: '日间', dusk: '暮色', night: '夜色' }
  let assetId = 'woodland-v1'
  let imageFailed = false
  const updateStatus = () => {
    const parts = [assets[assetId].name, toneNames[scene.dataset.tone], scene.dataset.crop === 'banner' ? '窄幅标题图' : '完整画幅']
    if (scene.dataset.fog === 'true') parts.push('薄雾')
    if (imageFailed) parts.push('图片载入失败，使用中性背景')
    document.getElementById('preview-status').textContent = parts.join(' · ')
  }
  sceneImage.addEventListener('error', () => { imageFailed = true; sceneImage.hidden = true; updateStatus() })
  sceneImage.addEventListener('load', () => { if (assetId !== 'unknown') { imageFailed = false; sceneImage.hidden = false; updateStatus() } })
  document.querySelectorAll('[data-asset]').forEach(button => button.addEventListener('click', () => {
    assetId = button.dataset.asset
    const asset = assets[assetId]
    imageFailed = false
    document.querySelectorAll('[data-asset]').forEach(control => control.setAttribute('aria-pressed', String(control === button)))
    sceneImage.hidden = assetId === 'unknown'
    if (assetId !== 'unknown') { sceneImage.src = `${assetId}.png`; sceneImage.alt = asset.alt }
    document.getElementById('scene-name').textContent = asset.name
    document.getElementById('scene-copy').textContent = asset.copy
    document.getElementById('scene-number').textContent = asset.number
    document.getElementById('scene-usage').textContent = asset.usage
    updateStatus()
  }))
  document.querySelectorAll('button[data-tone]').forEach(button => button.addEventListener('click', () => {
    scene.dataset.tone = button.dataset.tone
    document.querySelectorAll('button[data-tone]').forEach(control => control.setAttribute('aria-pressed', String(control === button)))
    updateStatus()
  }))
  document.getElementById('fog-toggle').addEventListener('change', event => { scene.dataset.fog = String(event.target.checked); updateStatus() })
  document.getElementById('crop-toggle').addEventListener('change', event => { scene.dataset.crop = event.target.checked ? 'banner' : 'full'; updateStatus() })
})()
