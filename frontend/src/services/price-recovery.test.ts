import { describe, expect, it, vi } from 'vitest'
import { createPriceRecovery } from './price-recovery'
import type { PriceRecoveryResponse } from '@/types'

const request = { product_ids: ['product'], source_ids: ['coope'], city_id: 'comodoro', branch_ids: ['branch'] }
const response: PriceRecoveryResponse = { availableProductIds: ['product'], missingProductIds: [], attemptedProductIds: ['product'], errors: [] }

describe('automatic price recovery', () => {
  it('checks freshness every time but throttles repeated external attempts', async () => {
    const client = { recoverProductPrices: vi.fn().mockResolvedValue(response) }
    const recovery = createPriceRecovery(client)
    await recovery.recover(request)
    await recovery.recover(request)
    expect(client.recoverProductPrices.mock.calls.map(([call]) => call.refresh_missing)).toEqual([true, false])
    recovery.reset()
    await recovery.recover(request)
    expect(client.recoverProductPrices.mock.lastCall?.[0].refresh_missing).toBe(true)
  })

  it('keeps attempts scoped to city, sources and branches', async () => {
    const client = { recoverProductPrices: vi.fn().mockResolvedValue(response) }
    const recovery = createPriceRecovery(client)
    await recovery.recover(request)
    await recovery.recover({ ...request, city_id: 'rada' })
    await recovery.recover({ ...request, source_ids: ['anonima'] })
    await recovery.recover({ ...request, branch_ids: ['other'] })
    expect(client.recoverProductPrices.mock.calls.every(([call]) => call.refresh_missing)).toBe(true)
  })

  it('allows a new fallback attempt after the cooldown expires', async () => {
    const clock = vi.spyOn(Date, 'now').mockReturnValue(100_000)
    try {
      const client = { recoverProductPrices: vi.fn().mockResolvedValue(response) }
      const recovery = createPriceRecovery(client)
      await recovery.recover(request)
      clock.mockReturnValue(160_000)
      await recovery.recover(request)
      expect(client.recoverProductPrices.mock.lastCall?.[0].refresh_missing).toBe(true)
    } finally {
      clock.mockRestore()
    }
  })

  it('coalesces duplicate in-flight checks', async () => {
    let resolve!: (value: PriceRecoveryResponse) => void
    const client = { recoverProductPrices: vi.fn(() => new Promise<PriceRecoveryResponse>((done) => { resolve = done })) }
    const recovery = createPriceRecovery(client)
    const first = recovery.recover(request)
    const second = recovery.recover(request)
    resolve(response)
    expect(await first).toEqual(response)
    expect(await second).toEqual(response)
    expect(client.recoverProductPrices).toHaveBeenCalledTimes(1)
  })
})
