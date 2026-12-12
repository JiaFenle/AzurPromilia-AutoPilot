import assert from 'node:assert/strict'
import { createServer } from 'vite'

const server = await createServer({ server: { middlewareMode: true, hmr: false }, appType: 'custom',
  optimizeDeps: { noDiscovery: true, include: [] } })
try {
  const { discoveryEntries } = await server.ssrLoadModule('/src/features/discoveries/discovery-entries.ts')
  const { gameMapPoints, gameMapMarkers, placeGameMapCard } = await server.ssrLoadModule('/src/features/discoveries/game-map-markers.ts')
  const point = (ref, extra = {}) => ({ map_id: 'forest', ref, cycle_start: 100, position: [0, 0],
    position_allowed: true, ...extra })
  const entries = discoveryEntries('forest', { groups: [point('s', {group_id:'g',members:[{ref:'s'}]}),
    point('old', {cycle_start:20}), point('other', {map_id:'other'}), point('reviewed')],
    sightings:[point('s', {suspected:true}), point('unknown', {suspected:true,position:null,estimated_position:[20,10]})] },
    {groups:[point('egg'),point('gone',{vanished:true})],pending:[point('p',{position:null, player_pose:[4,8],bearing_deg:90}),
      point('missing',{position:null,player_pose:[3,4]})]})
  const active = gameMapPoints(entries, 'forest', {'sightings:reviewed':{status:'false_positive'}}, 100)
  const markers = gameMapMarkers(active, [.01,0,.5,0,-.01,.5])
  assert.deepEqual(markers.map(m => m.key).sort(), ['sightings:g','eggs:egg','eggs:p','sightings:unknown'].sort())
  const kinds = Object.fromEntries(markers.map(m => [m.key,m.layer]))
  assert.deepEqual(kinds, {'sightings:g':'special','eggs:egg':'egg','eggs:p':'suspected','sightings:unknown':'suspected'})
  assert.equal(markers.find(m=>m.key==='eggs:p').bearing,90)
  assert.equal(markers.find(m=>m.key==='sightings:unknown').x,.7)
  assert.equal(gameMapMarkers(active,[0,0,2,0,0,2]).length,0)
  const patrol = discoveryEntries('forest', { groups: [
    point('child', { run_id: 'child', position: [120, 20] }),
    point('other', { map_id: 'other' }), point('reviewed'),
  ] }, { groups: [point('merged', { cycle_start: 20, last_seen: 110, run_id: 'older' })] })
  const points = gameMapPoints(patrol, 'forest', { 'sightings:reviewed': { status: 'captured' } }, 100)
  assert.deepEqual(points.map(p => p.key).sort(), ['eggs:merged', 'sightings:child'])
  assert.equal(gameMapMarkers(points, [.01,0,.5,0,-.01,.5]).length, 1)
  assert.equal(gameMapMarkers(points, [.002,0,.5,0,-.002,.5]).length, 2)
  assert.equal(markers.find(m => m.key === 'sightings:g').item.ref, 's')
  assert.equal(markers.find(m => m.key === 'eggs:p').kind, 'eggs')
  assert.equal(markers.find(m => m.key === 'eggs:p').position, null)
  assert.deepEqual(markers.find(m => m.key === 'sightings:unknown').position, [20, 10])
  assert.deepEqual(placeGameMapCard(400, 400, 800, 600, 224, 200), { left: 288, top: 178 })
  assert.deepEqual(placeGameMapCard(10, 10, 800, 600, 224, 200), { left: 8, top: 32 })
  assert.deepEqual(placeGameMapCard(795, 595, 800, 600, 224, 200), { left: 568, top: 373 })
  console.log('Verified marker layers, review filtering, coordinate projection and card placement.')
} finally { await server.close() }
