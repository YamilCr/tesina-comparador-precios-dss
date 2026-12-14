import type { RankingWeights } from '@/types'

type DecimalInput = string | number
type Fraction = { numerator: bigint; denominator: bigint }
const scoreScale = 10n ** 12n

// Parse decimal text exactly, including scientific notation from Number.toString().
const fraction = (input: DecimalInput): Fraction => {
  const text = String(input)
  const match = /^([+-]?)(\d+)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(text)
  if (!match || !Number.isFinite(Number(text))) throw new Error('Valor decimal inválido.')
  const digits = `${match[2]}${match[3] ?? ''}`
  const exponent = Number(match[4] ?? 0) - (match[3]?.length ?? 0)
  const sign = match[1] === '-' ? -1n : 1n
  return exponent >= 0
    ? { numerator: sign * BigInt(digits) * 10n ** BigInt(exponent), denominator: 1n }
    : { numerator: sign * BigInt(digits), denominator: 10n ** BigInt(-exponent) }
}

const add = (a: Fraction, b: Fraction): Fraction => ({
  numerator: a.numerator * b.denominator + b.numerator * a.denominator,
  denominator: a.denominator * b.denominator,
})
const subtract = (a: Fraction, b: Fraction): Fraction => add(a, { ...b, numerator: -b.numerator })
const multiply = (a: Fraction, b: Fraction): Fraction => ({
  numerator: a.numerator * b.numerator, denominator: a.denominator * b.denominator,
})
const compare = (a: Fraction, b: Fraction) => {
  const difference = a.numerator * b.denominator - b.numerator * a.denominator
  return difference < 0n ? -1 : difference > 0n ? 1 : 0
}
const one: Fraction = { numerator: 1n, denominator: 1n }

const finiteDecimal = (value: Fraction): string => {
  const sign = value.numerator < 0n ? '-' : ''
  const numerator = value.numerator < 0n ? -value.numerator : value.numerator
  const whole = numerator / value.denominator
  let remainder = numerator % value.denominator
  let decimals = ''
  while (remainder) {
    remainder *= 10n
    decimals += String(remainder / value.denominator)
    remainder %= value.denominator
  }
  return `${sign}${whole}${decimals ? `.${decimals}` : ''}`
}

export const complementaryPercentage = (percentage: number): number =>
  Number(finiteDecimal(subtract(fraction(100), fraction(percentage))))

export const rankingWeightsFromPercentage = (percentage: number): RankingWeights => {
  if (!Number.isFinite(percentage) || percentage < 0 || percentage > 100) {
    throw new Error('La ponderación debe estar entre 0 y 100.')
  }
  const cost = multiply(fraction(percentage), fraction('0.01'))
  return { price: finiteDecimal(cost), distance: finiteDecimal(subtract(one, cost)) }
}

const normalizeCost = (value: DecimalInput, values: DecimalInput[]): Fraction => {
  const parsed = values.map(fraction)
  const minimum = parsed.reduce((a, b) => compare(a, b) <= 0 ? a : b)
  const maximum = parsed.reduce((a, b) => compare(a, b) >= 0 ? a : b)
  if (compare(minimum, maximum) === 0) return one
  const numerator = subtract(maximum, fraction(value))
  const denominator = subtract(maximum, minimum)
  return {
    numerator: numerator.numerator * denominator.denominator,
    denominator: numerator.denominator * denominator.numerator,
  }
}

export const scoreString = (units: bigint): string =>
  `${units / scoreScale}.${String(units % scoreScale).padStart(12, '0')}`

export const rankCanonicalScores = <T extends { branchId: string; scoreUnits: bigint }>(items: T[]) => {
  const ordered = [...items].sort((left, right) => {
    if (left.scoreUnits !== right.scoreUnits) return left.scoreUnits > right.scoreUnits ? -1 : 1
    return left.branchId < right.branchId ? -1 : left.branchId > right.branchId ? 1 : 0
  })
  let position = 0
  return ordered.map((item, index) => {
    if (!index || item.scoreUnits !== ordered[index - 1].scoreUnits) position = index + 1
    return { ...item, position }
  })
}

export const recommendationLabel = (ranking: Array<{ posicion: number }>, position: number): string | null =>
  position !== 1 ? null : ranking.filter((item) => item.posicion === 1).length > 1
    ? 'Recomendación compartida' : 'Recomendada'

export const validateRankingWeights = (weights: RankingWeights): void => {
  const price = fraction(weights.price)
  const distance = fraction(weights.distance)
  if (Object.keys(weights).some((key) => key !== 'price' && key !== 'distance') ||
    price.numerator < 0n || distance.numerator < 0n || compare(add(price, distance), one) !== 0) {
    throw new Error('Los pesos deben ser costo y distancia, no negativos y sumar exactamente 1.')
  }
}

/** Canonical WSM score, rounded once at 12 decimals with ROUND_HALF_UP. */
export const calculateRankingScore = (
  cost: DecimalInput,
  distance: DecimalInput,
  costs: DecimalInput[],
  distances: DecimalInput[],
  weights: RankingWeights,
): { units: bigint; score: string } => {
  if (!costs.length || !distances.length) throw new Error('Se requiere una alternativa completa.')
  validateRankingWeights(weights)
  const priceWeight = fraction(weights.price)
  const distanceWeight = fraction(weights.distance)
  const value = add(
    multiply(priceWeight, normalizeCost(cost, costs)),
    multiply(distanceWeight, normalizeCost(distance, distances)),
  )
  const scaled = value.numerator * scoreScale
  const rounded = scaled / value.denominator +
    (2n * (scaled % value.denominator) >= value.denominator ? 1n : 0n)
  return { units: rounded, score: scoreString(rounded) }
}
