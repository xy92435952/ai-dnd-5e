import { slowCubeFaces } from '../../utils/combat'

export default function SlowCubePlacementFields({ placement, onChange }) {
  return <div className="banishment-target-options">
    <label>出发面<select value={placement.face}
      onChange={event => onChange({ ...placement, face: event.target.value })}>
      {Object.entries(slowCubeFaces).map(([face, { label }]) => <option key={face} value={face}>{label}</option>)}
    </select></label>
    <label>原点高度（尺）<input type="number" min={0} max={10000} step={1} value={placement.height}
      onChange={event => onChange({ ...placement, height: event.target.value })} /></label>
    <label><input type="checkbox" checked={placement.includeOrigin}
      onChange={event => onChange({ ...placement, includeOrigin: event.target.checked })} />可选原点处的生物</label>
  </div>
}
