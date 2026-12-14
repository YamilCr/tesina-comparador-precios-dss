import { describe, expect, it } from 'vitest'

import fixtures from './rankingScore.fixtures.json'
import {
  calculateRankingScore, complementaryPercentage, rankCanonicalScores,
  rankingWeightsFromPercentage, recommendationLabel,
} from './rankingScore'

describe('canonical ranking scores shared with the backend', () => {
  it.each(fixtures)('$name', ({ costs, distances, weights, scores, positions }) => {
    const results = costs.map((cost, index) => {
      const result = calculateRankingScore(cost, distances[index], costs, distances, weights)
      return { branchId: String(index), scoreUnits: result.units, score: result.score }
    })
    expect(results.map((item) => item.score)).toEqual(scores)
    expect(rankCanonicalScores(results).map((item) => item.position)).toEqual(positions)
  })

  it('uses stable identifiers only for display order within canonical ties', () => {
    const tied = rankCanonicalScores([
      { branchId: 'b', scoreUnits: 1000000000000n },
      { branchId: 'a', scoreUnits: 1000000000000n },
      { branchId: 'c', scoreUnits: 0n },
    ])
    expect(tied.map((item) => [item.branchId, item.position])).toEqual([['a', 1], ['b', 1], ['c', 3]])
    const ranking = tied.map((item) => ({ posicion: item.position }))
    expect(recommendationLabel(ranking, 1)).toBe('Recomendación compartida')
    expect(recommendationLabel(ranking, 3)).toBeNull()
    expect(recommendationLabel([{ posicion: 1 }], 1)).toBe('Recomendada')
  })

  it('rejects invalid weights rather than normalizing them silently', () => {
    expect(() => calculateRankingScore(1, 1, [1], [1], { price: '0.6', distance: '0.3' })).toThrow()
    expect(() => calculateRankingScore(1, 1, [1], [1], { price: '-0.1', distance: '1.1' })).toThrow()
  })
})

describe('decimal weight serialization', () => {
  it.each([
    [70, '0.7', '0.3'], [33.3, '0.333', '0.667'],
    [22.25, '0.2225', '0.7775'], [100, '1', '0'], [0, '0', '1'],
    [0.000001, '0.00000001', '0.99999999'],
  ])('serializes %s without float division drift', (percentage, price, distance) => {
    expect(rankingWeightsFromPercentage(Number(percentage))).toEqual({ price, distance })
  })
  it('calculates fractional complementary percentages without binary subtraction drift', () => {
    expect(complementaryPercentage(33.3)).toBe(66.7)
    expect(complementaryPercentage(66.7)).toBe(33.3)
    expect(() => rankingWeightsFromPercentage(Number.NaN)).toThrow()
  })
})
