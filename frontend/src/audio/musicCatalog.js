// All tracks are self-hosted. Source credits and CC0 licenses: /audio/manifest.json.
const track = (file, title) => ({ src: `/audio/music/${file}.mp3`, title })
export const MUSIC_PLAYLISTS = {
  hub: { title: '城镇与酒馆', tracks: [
    track('hub', '旅途的起点'),
    track('hub-old-tower-inn', '古塔旅店'),
    track('hub-crowded-pub', '热闹的酒馆'),
    track('hub-magic-bottle-town', '魔瓶小镇'),
  ] },
  explore: { title: '旅途与地下城', tracks: [
    track('explore', '踏上冒险'),
    track('explore-medieval-road', '古道远行'),
    track('explore-great-labyrinth', '迷宫深处'),
    track('explore-qetzyl-dungeon', '遗迹回响'),
  ] },
  combat: { title: '交锋与决战', tracks: [
    track('combat', '希望之战'),
    track('combat-battle-theme-a', '迎敌'),
    track('combat-final-battle', '背水一战'),
    track('combat-samurai-clash', '刀锋交错'),
  ] },
}
