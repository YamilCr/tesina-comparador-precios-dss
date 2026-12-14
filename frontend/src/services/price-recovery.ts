import type { DataClient, PriceRecoveryRequest, PriceRecoveryResponse } from '@/types'

export const createPriceRecovery = (client: Pick<DataClient, 'recoverProductPrices'>) => {
  const attempts = new Map<string, number>()
  const pending = new Map<string, Promise<PriceRecoveryResponse>>()
  return {
    reset: () => attempts.clear(),
    recover: async (request: PriceRecoveryRequest) => {
      const key = JSON.stringify([
        request.city_id, [...request.source_ids].sort(),
        request.branch_ids ? [...request.branch_ids].sort() : null,
        [...request.product_ids].sort(),
      ])
      const inFlight = pending.get(key)
      if (inFlight) return inFlight
      const now = Date.now()
      const refresh = request.refresh_missing !== false && now - (attempts.get(key) ?? -Infinity) >= 60_000
      if (attempts.size > 200) attempts.clear()
      if (refresh) attempts.set(key, now)
      const result = client.recoverProductPrices({ ...request, refresh_missing: refresh })
      pending.set(key, result)
      try {
        return await result
      } finally {
        pending.delete(key)
      }
    },
  }
}
