import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { rankingWeightsFromPercentage } from '@/lib/rankingScore'
import { useComparisonStore } from './comparison'

const storageKey = 'dss-precios-comparison'
const item = { product: { id: 'product', nombre: 'Leche 1 L', marca: null, categoria: null,
  unidad_medida: 'L', contenido_neto: '1', codigo_interno: null }, quantity: 2 }
let saved = new Map<string, string>()
let store: ReturnType<typeof useComparisonStore> | undefined

beforeEach(() => {
  setActivePinia(createPinia())
  saved = new Map()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value) },
  })
})
afterEach(() => {
  store?.$dispose()
  store = undefined
  vi.unstubAllGlobals()
})

describe('two-criterion preferences', () => {
  it('starts and resets at 70/30 with a canonical v2 preference', async () => {
    store = useComparisonStore()
    expect([store.priceWeight, store.distanceWeight]).toEqual([70, 30])
    store.priceWeight = 45
    expect(store.distanceWeight).toBe(55)
    store.distanceWeight = 60
    expect(store.priceWeight).toBe(40)
    store.addProduct(item.product)
    store.reset()
    await nextTick()
    expect([store.priceWeight, store.distanceWeight, store.items.length]).toEqual([70, 30, 0])
    expect(JSON.parse(saved.get(storageKey)!)).toEqual({ version: 2, cityId: '', items: [], priceWeight: 70 })
  })

  it.each([[60, 30, 70], [20, 30, 70], [0, 100, 0], [100, 0, 100], [20, 66.7, 33.3]])(
    'migrates legacy %s/%s to effective cost %s', (priceWeight, distanceWeight, effective) => {
      saved.set(storageKey, JSON.stringify({ cityId: 'city', items: [item], priceWeight, distanceWeight }))
      store = useComparisonStore()
      expect(store.priceWeight).toBe(effective)
      expect(store.distanceWeight).toBe(distanceWeight)
      expect(store.items).toEqual([item])
      expect(store.cityId).toBe('city')
      const migrated = JSON.parse(saved.get(storageKey)!)
      expect(migrated).toEqual({ version: 2, cityId: 'city', items: [item], priceWeight: effective })
      store.$dispose()
      setActivePinia(createPinia())
      store = useComparisonStore()
      expect(store.priceWeight).toBe(effective)
    },
  )

  it.each([
    { priceWeight: -5, distanceWeight: 30 }, { priceWeight: '60', distanceWeight: 30 },
    { priceWeight: 80, distanceWeight: 30 }, { version: 2, priceWeight: 101 },
    { priceWeight: null, distanceWeight: 30 }, { priceWeight: 20 },
  ])('restores default weights while keeping valid basket and city: %o', (weights) => {
    saved.set(storageKey, JSON.stringify({ cityId: 'city', items: [item, null, { quantity: -1 }], ...weights }))
    store = useComparisonStore()
    expect([store.priceWeight, store.distanceWeight]).toEqual([70, 30])
    expect(store.cityId).toBe('city')
    expect(store.items).toEqual([item])
  })

  it.each(['null', '[]', '{broken'])('recovers from invalid storage %s', (value) => {
    saved.set(storageKey, value)
    store = useComparisonStore()
    expect([store.priceWeight, store.distanceWeight]).toEqual([70, 30])
  })

  it('keeps fractional preferences and sends exact complementary decimal strings', () => {
    saved.set(storageKey, JSON.stringify({ version: 2, priceWeight: 33.3 }))
    store = useComparisonStore()
    expect(store.distanceWeight).toBe(66.7)
    expect(rankingWeightsFromPercentage(store.priceWeight)).toEqual({ price: '0.333', distance: '0.667' })
    store.distanceWeight = 22.25
    expect(store.priceWeight).toBe(77.75)
    expect(rankingWeightsFromPercentage(store.priceWeight)).toEqual({ price: '0.7775', distance: '0.2225' })
  })

  it('continues in memory if storage reads and writes fail', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('disabled') },
      setItem: () => { throw new Error('full') },
    })
    store = useComparisonStore()
    store.priceWeight = 80
    store.addProduct(item.product)
    await nextTick()
    expect(store.distanceWeight).toBe(20)
    expect(store.items).toHaveLength(1)
  })
})
