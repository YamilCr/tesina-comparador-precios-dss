import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'

import { complementaryPercentage } from '@/lib/rankingScore'
import type { BasketItem, Product } from '@/types'

const storageKey = 'dss-precios-comparison'
const validWeight = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100
const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)

const loadPersistedState = (): Record<string, unknown> => {
  try {
    const raw = localStorage.getItem(storageKey)
    const parsed: unknown = raw ? JSON.parse(raw) : null
    return record(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

const loadWeight = (persisted: Record<string, unknown>): number => {
  if (persisted.version === 2) return validWeight(persisted.priceWeight) ? persisted.priceWeight : 70
  if (persisted.version === undefined && validWeight(persisted.priceWeight) &&
    validWeight(persisted.distanceWeight) && persisted.priceWeight + persisted.distanceWeight <= 100) {
    return complementaryPercentage(persisted.distanceWeight)
  }
  return 70
}

const loadItems = (value: unknown): BasketItem[] => {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is BasketItem => record(item) && record(item.product) &&
    typeof item.product.id === 'string' && item.product.id.length > 0 &&
    typeof item.product.nombre === 'string' && typeof item.quantity === 'number' &&
    Number.isFinite(item.quantity) && item.quantity > 0)
}

export const useComparisonStore = defineStore('comparison', () => {
  const persisted = loadPersistedState()
  const cityId = ref(typeof persisted.cityId === 'string' ? persisted.cityId : '')
  const items = ref<BasketItem[]>(loadItems(persisted.items))
  const priceWeight = ref(loadWeight(persisted))
  const distanceWeight = computed({
    get: () => validWeight(priceWeight.value) ? complementaryPercentage(priceWeight.value) : Number.NaN,
    set: (value: number) => {
      if (validWeight(value)) priceWeight.value = complementaryPercentage(value)
    },
  })
  const hasValidWeights = computed(() => validWeight(priceWeight.value))
  const totalProducts = computed(() => items.value.length)

  const persist = () => {
    try {
      localStorage.setItem(storageKey, JSON.stringify({
        version: 2,
        cityId: cityId.value,
        items: items.value,
        priceWeight: validWeight(priceWeight.value) ? priceWeight.value : 70,
      }))
    } catch {
      // Storage may be disabled or full; comparison remains usable in memory.
    }
  }

  watch([cityId, items, priceWeight], persist, { deep: true, immediate: true })

  const addProduct = (product: Product) => {
    const existing = items.value.find((item) => item.product.id === product.id)
    if (existing) {
      existing.quantity += 1
      return
    }
    items.value.push({ product, quantity: 1 })
  }

  const updateQuantity = (productId: string, quantity: number) => {
    const item = items.value.find((candidate) => candidate.product.id === productId)
    if (!item) return
    item.quantity = Math.max(0.1, Number.isFinite(quantity) ? quantity : 1)
  }

  const removeProduct = (productId: string) => {
    items.value = items.value.filter((item) => item.product.id !== productId)
  }

  const reset = () => {
    items.value = []
    priceWeight.value = 70
  }

  return {
    cityId,
    items,
    priceWeight,
    distanceWeight,
    hasValidWeights,
    totalProducts,
    addProduct,
    updateQuantity,
    removeProduct,
    reset,
  }
})
