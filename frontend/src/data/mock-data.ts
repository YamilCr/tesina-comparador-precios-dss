import { calculateRankingScore, rankCanonicalScores, validateRankingWeights } from '@/lib/rankingScore'
import type {
  Branch,
  Category,
  City,
  CurrentPrice,
  DataClient,
  Paginated,
  PriceFilters,
  Product,
  RankingRequest,
  RankingResponse,
  Supermarket,
  SubstitutionCandidate,
  UnpricedSubstitutionCandidate,
} from '@/types'

const observedAt = '2026-06-01T10:00:00+00:00'

const ids = {
  comodoro: '00000000-0000-4000-8000-000000000001',
  rada: '00000000-0000-4000-8000-000000000002',
  laCentro: '10000000-0000-4000-8000-000000000001',
  carrefour: '10000000-0000-4000-8000-000000000002',
  changomas: '10000000-0000-4000-8000-000000000003',
  laRada: '10000000-0000-4000-8000-000000000004',
}

export const mockProducts: Product[] = [
  { id: '20000000-0000-4000-8000-000000000001', nombre: 'Coca Cola 2.25 L', marca: 'Coca Cola', categoria: 'Bebidas', unidad_medida: 'L', contenido_neto: '2.25', codigo_interno: 'BEB-COCA-225' },
  { id: '20000000-0000-4000-8000-000000000002', nombre: 'Leche Entera 1 L', marca: 'La Serenísima', categoria: 'Lácteos', unidad_medida: 'L', contenido_neto: '1', codigo_interno: 'LAC-LECHE-001' },
  { id: '20000000-0000-4000-8000-000000000003', nombre: 'Arroz Largo Fino 1 Kg', marca: 'Marolio', categoria: 'Almacén', unidad_medida: 'KG', contenido_neto: '1', codigo_interno: 'ALM-ARROZ-001' },
  { id: '20000000-0000-4000-8000-000000000004', nombre: 'Lavandina 1 L', marca: 'Ayudín', categoria: 'Limpieza', unidad_medida: 'L', contenido_neto: '1', codigo_interno: 'LIM-LAV-001' },
  { id: '20000000-0000-4000-8000-000000000005', nombre: 'Papel Higiénico 4 Rollos', marca: 'Elite', categoria: 'Higiene personal', unidad_medida: 'PACK', contenido_neto: '4', codigo_interno: 'HIG-PAPEL-004' },
]

const substitutionProduct: Product = { ...mockProducts[1], id: '20000000-0000-4000-8000-000000000006', nombre: 'Leche Entera SanCor 1 L', marca: 'SanCor', codigo_interno: 'LAC-SANCOR-001' }
const catalog = [...mockProducts, substitutionProduct]

const categories: Category[] = ['Almacén', 'Bebidas', 'Higiene personal', 'Lácteos', 'Limpieza'].map((nombre, index) => ({
  id: `30000000-0000-4000-8000-00000000000${index + 1}`,
  nombre,
}))

const cities: City[] = [
  { id: ids.comodoro, nombre: 'Comodoro Rivadavia', provincia: 'Chubut', latitud: -45.8641, longitud: -67.4966 },
  { id: ids.rada, nombre: 'Rada Tilly', provincia: 'Chubut', latitud: -45.9269, longitud: -67.5542 },
]

const supermarkets: Supermarket[] = [
  { id: '40000000-0000-4000-8000-000000000001', nombre: 'La Anónima' },
  { id: '40000000-0000-4000-8000-000000000002', nombre: 'Carrefour' },
  { id: '40000000-0000-4000-8000-000000000003', nombre: 'Chango Más' },
  { id: '40000000-0000-4000-8000-000000000004', nombre: 'Jumbo' },
]

const branches: Branch[] = [
  { id: ids.laCentro, supermercado_id: supermarkets[0].id, nombre: 'Sucursal 024 Alem', direccion: 'Leandro Alem 962', supermercado: 'La Anónima', ciudad: 'Comodoro Rivadavia', latitud: -45.860429, longitud: -67.498914, coordenadas_verificadas: true, fuente_coordenadas: 'La Anónima y OpenStreetMap' },
  { id: ids.carrefour, supermercado_id: supermarkets[1].id, nombre: 'Comodoro Centro', direccion: 'Pellegrini 851', supermercado: 'Carrefour', ciudad: 'Comodoro Rivadavia', latitud: -45.861941, longitud: -67.480174, coordenadas_verificadas: true, fuente_coordenadas: 'Carrefour y OpenStreetMap' },
  { id: ids.changomas, supermercado_id: supermarkets[2].id, nombre: 'Comodoro', direccion: 'Enrique Girolamo 3100', supermercado: 'Chango Más', ciudad: 'Comodoro Rivadavia', latitud: -45.883411, longitud: -67.524666, coordenadas_verificadas: true, fuente_coordenadas: 'Más Online y verificación cartográfica' },
  { id: ids.laRada, supermercado_id: supermarkets[0].id, nombre: 'Rada Tilly', direccion: 'Francisco Luque 1200', supermercado: 'La Anónima', ciudad: 'Rada Tilly', latitud: -45.929773, longitud: -67.572098, coordenadas_verificadas: true, fuente_coordenadas: 'La Anónima y OpenStreetMap' },
]

const prices: Record<string, number[]> = {
  [ids.laCentro]: [2600, 1450, 1800, 1200, 3200],
  [ids.carrefour]: [2550, 1500, 1750, 1150, 3150],
  [ids.changomas]: [2500, 1420, 1700, 1100, 3300],
  [ids.laRada]: [2700, 1480, 1850, 1250, 3400],
}

const distances: Record<string, Record<string, number>> = {
  [ids.comodoro]: { [ids.laCentro]: 1.1, [ids.carrefour]: 1.6, [ids.changomas]: 2, [ids.laRada]: 8.3 },
  [ids.rada]: { [ids.laCentro]: 8.2, [ids.carrefour]: 7.2, [ids.changomas]: 8.6, [ids.laRada]: 0.5 },
}

const distanceToBranch = (city: City, branch: Branch, request: RankingRequest): number => {
  if (request.origin_latitude === undefined || request.origin_longitude === undefined) {
    return distances[city.id][branch.id]
  }
  const radians = Math.PI / 180
  const lat1 = request.origin_latitude * radians
  const lat2 = branch.latitud * radians
  const latitudeDifference = (branch.latitud - request.origin_latitude) * radians
  const longitudeDifference = (branch.longitud - request.origin_longitude) * radians
  const arc = Math.sin(latitudeDifference / 2) ** 2 +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(longitudeDifference / 2) ** 2
  return 6371 * 2 * Math.asin(Math.min(1, Math.sqrt(arc)))
}

// Controlled demo: this extra product is absent in La Anonima, without changing the original seed.
const productPrice = (branchId: string, productId: string): number | undefined => {
  if (productId === substitutionProduct.id) return [ids.laCentro, ids.laRada].includes(branchId) ? undefined : 1550
  return prices[branchId]?.[mockProducts.findIndex((p) => p.id === productId)]
}
const mockCompatible = (original: string, replacement: string) => {
  const left = catalog.find((product) => product.id === original)
  const right = catalog.find((product) => product.id === replacement)
  return Boolean(left && right && left.id !== right.id && left.categoria === right.categoria &&
    left.nombre.split(' ')[0].toLocaleLowerCase() === right.nombre.split(' ')[0].toLocaleLowerCase())
}
const suggestionProduct = (p: Product): SubstitutionCandidate['product'] => ({
  id: p.id, normalized_name: p.nombre, brand_name: p.marca, image_url: p.image_url,
  net_content: p.contenido_neto, unit_measure: p.unidad_medida,
})
const mockCandidate = (branchId: string, original: string, replacement: Product, quantity: string): SubstitutionCandidate => ({
  original_product_id: original, original_name: catalog.find((p) => p.id === original)?.nombre,
  product: suggestionProduct(replacement), quantity, unit_price: String(productPrice(branchId, replacement.id)),
  subtotal: String(productPrice(branchId, replacement.id)! * Number(quantity)), currency: 'ARS',
  observed_at: observedAt, price_branch_id: branchId, inferred_from_chain: false,
  compatibility_reason: 'Producto de la misma familia; revisá tipo, variante y presentación antes de elegirlo.',
})

const paginate = <T>(items: T[]): Paginated<T> => ({
  items,
  pagination: { page: 1, page_size: 20, total: items.length },
})

const currentPriceRows = (): CurrentPrice[] =>
  branches.flatMap((branch) =>
    catalog.filter((product) => productPrice(branch.id, product.id) !== undefined).map((product, index) => ({
      id: `${branch.id}-${index}`,
      productId: product.id,
      producto: product.nombre,
      producto_fuente: product.nombre,
      sucursal: branch.nombre,
      direccion: branch.direccion,
      supermercado: branch.supermercado,
      ciudad: branch.ciudad ?? '',
      precio: productPrice(branch.id, product.id)!.toFixed(2),
      moneda: 'ARS',
      fecha_relevamiento: observedAt,
      disponible: true,
      promocion: false,
      calidad: 'fresh' as const,
      motivo_calidad: null,
      antiguedad_dias: 0,
    })),
  )

export const mockApi: DataClient = {
  async health() {
    return { status: 'ok', service: 'dss-precios-mock' }
  },
  async products(query = '') {
    const search = query.trim().toLocaleLowerCase('es')
    return paginate(catalog.filter((product) => product.nombre.toLocaleLowerCase('es').includes(search)))
  },
  async categories() {
    return { items: categories }
  },
  async cities() {
    return { items: cities }
  },
  async supermarkets() {
    return { items: supermarkets }
  },
  async branches(cityId, supermarketId) {
    const cityName = cities.find((city) => city.id === cityId)?.nombre
    const supermarketName = supermarkets.find((supermarket) => supermarket.id === supermarketId)?.nombre
    return paginate(branches.filter((branch) => (!cityName || branch.ciudad === cityName) && (!supermarketName || branch.supermercado === supermarketName)))
  },
  async currentPrices(filters: PriceFilters = {}) {
    const productName = catalog.find((product) => product.id === filters.productId)?.nombre
    const cityName = cities.find((city) => city.id === filters.cityId)?.nombre
    const branchName = branches.find((branch) => branch.id === filters.branchId)?.nombre
    const supermarketName = supermarkets.find((supermarket) => supermarket.id === filters.supermarketId)?.nombre
    return paginate(
      currentPriceRows().filter((price) =>
        (!productName || price.producto === productName) &&
        (!cityName || price.ciudad === cityName) &&
        (!branchName || price.sucursal === branchName) &&
        (!supermarketName || price.supermercado === supermarketName),
      ),
    )
  },
  async scrapingSources() {
    return { items: [] }
  },
  async refreshPrices() {
    return { results: [] }
  },
  async recoverProductPrices(request) {
    const city = cities.find((item) => item.id === request.city_id)
    const availableProductIds = request.product_ids.filter((id) =>
      branches.some((branch) => branch.ciudad === city?.nombre &&
        (!request.branch_ids || request.branch_ids.includes(branch.id)) &&
        productPrice(branch.id, id) !== undefined))
    return {
      availableProductIds,
      missingProductIds: request.product_ids.filter((id) => !availableProductIds.includes(id)),
      attemptedProductIds: [],
      errors: [],
    }
  },
  async substitutions(request) {
    if (!branches.some((b) => b.id === request.branch_id)) throw new Error('Sucursal no habilitada.')
    return {
      branch_id: request.branch_id, evaluated_at: observedAt,
      items: request.items.filter((line) => productPrice(request.branch_id, line.product_id) === undefined).map((line) => {
        const original = catalog.find((p) => p.id === line.product_id)
        if (!original) throw new Error('Producto inexistente.')
        return { original: suggestionProduct(original), quantity: line.quantity, reason: 'missing' as const,
          candidates: catalog.filter((p) => mockCompatible(original.id, p.id) && productPrice(request.branch_id, p.id) !== undefined)
            .map((p) => mockCandidate(request.branch_id, original.id, p, line.quantity))
            .sort((a, b) => Number(a.subtotal) - Number(b.subtotal) || a.product.normalized_name.localeCompare(b.product.normalized_name)).slice(0, 3),
          unpriced_candidates: catalog.filter((p) => mockCompatible(original.id, p.id) && productPrice(request.branch_id, p.id) === undefined)
            .slice(0, 3).map((p): UnpricedSubstitutionCandidate => ({
              product: suggestionProduct(p), price_status: 'missing',
              compatibility_reason: 'Producto de la misma familia; revisá tipo, variante y presentación antes de elegirlo.',
            })),
        }
      }),
    }
  },
  async ranking(request: RankingRequest): Promise<RankingResponse> {
    validateRankingWeights(request.weights)
    const city = cities.find((candidate) => candidate.id === request.city_id) ?? cities[0]
    const selected = request.items.map((item) => ({
      product: catalog.find((product) => product.id === item.product_id),
      quantity: Number(item.quantity),
    }))
    const requestedBranchIds = request.branch_ids ? new Set(request.branch_ids) : null
    const eligibleBranches = branches.filter((branch) => !requestedBranchIds || requestedBranchIds.has(branch.id))
    const nearestByChain = new Map<string, Branch>()
    for (const branch of eligibleBranches) {
      const current = nearestByChain.get(branch.supermercado_id)
      if (!current || distanceToBranch(city, branch, request) < distanceToBranch(city, current, request) ||
        (distanceToBranch(city, branch, request) === distanceToBranch(city, current, request) && branch.id < current.id)) {
        nearestByChain.set(branch.supermercado_id, branch)
      }
    }
    const substitutions = request.substitutions ?? []
    const seen = new Set<string>()
    for (const s of substitutions) {
      const selectedBranch = branches.find((b) => b.id === s.branch_id)
      const key = `${selectedBranch?.supermercado_id}:${s.original_product_id}`
      if (seen.has(key) || !selectedBranch ||
        (requestedBranchIds && !requestedBranchIds.has(s.branch_id)) ||
        !request.items.some((i) => i.product_id === s.original_product_id) ||
        !mockCompatible(s.original_product_id, s.replacement_product_id)) throw new Error('Reemplazo inválido para esta línea y sucursal.')
      seen.add(key)
    }
    const selectionFor = (branch: Branch, product: string) => substitutions.find((s) =>
      branches.find((candidate) => candidate.id === s.branch_id)?.supermercado_id === branch.supermercado_id && s.original_product_id === product)
    const effective = (branch: Branch, product: string) => selectionFor(branch, product)?.replacement_product_id ?? product
    const evaluated = [...nearestByChain.values()].map((branch) => {
      const missing = selected.filter((item) => productPrice(branch.id, effective(branch, item.product!.id)) === undefined)
      const total = selected.reduce((sum, item) => {
        return sum + (productPrice(branch.id, effective(branch, item.product!.id)) ?? 0) * item.quantity
      }, 0)
      const details: Array<SubstitutionCandidate | UnpricedSubstitutionCandidate> = substitutions
        .filter((s) => branches.find((candidate) => candidate.id === s.branch_id)?.supermercado_id === branch.supermercado_id)
        .map((s) => {
          const product = catalog.find((p) => p.id === s.replacement_product_id)!
          const quantity = request.items.find((i) => i.product_id === s.original_product_id)!.quantity
          return productPrice(branch.id, product.id) === undefined
            ? { product: suggestionProduct(product), price_status: 'missing', original_product_id: s.original_product_id,
              original_name: catalog.find((p) => p.id === s.original_product_id)?.nombre, quantity,
              compatibility_reason: 'Producto de la misma familia; sin precio disponible.' }
            : mockCandidate(branch.id, s.original_product_id, product, quantity)
        })
      return { branch, total, distance: distanceToBranch(city, branch, request), missing, details }
    })
    const complete = evaluated.filter((c) => !c.missing.length)
    const maxTotal = complete.length ? Math.max(...complete.map((candidate) => candidate.total)) : 0
    const totals = complete.map((candidate) => candidate.total)
    const distanceValues = complete.map((candidate) => candidate.distance)
    const ranking = rankCanonicalScores(complete
      .map((candidate) => {
        const saving = maxTotal - candidate.total
        const canonical = calculateRankingScore(candidate.total, candidate.distance, totals, distanceValues, request.weights)
        return { candidate, saving, score: canonical.score, scoreUnits: canonical.units, branchId: candidate.branch.id }
      }))
      .map(({ candidate, saving, score, position }) => ({
        basket_type: candidate.details.length ? 'substituted' as const : 'original' as const,
        substitutions: candidate.details.filter((item): item is SubstitutionCandidate => 'unit_price' in item),
        posicion: position,
        sucursal: candidate.branch,
        total: candidate.total.toFixed(2),
        distancia_km: candidate.distance.toFixed(2),
        ahorro: saving.toFixed(2),
        puntaje: score,
      }))
    return {
      origen: {
        id: request.origin_latitude === undefined ? city.id : null,
        nombre: request.origin_latitude === undefined ? city.nombre : 'Tu ubicación',
        latitud: request.origin_latitude ?? city.latitud ?? 0,
        longitud: request.origin_longitude ?? city.longitud ?? 0,
        fuente: request.origin_latitude === undefined ? 'city' : 'user',
      },
      pesos: { precio: String(request.weights.price), distancia: String(request.weights.distance) },
      fecha_relevamiento: observedAt,
      ranking,
      incomplete: evaluated.filter((c) => c.missing.length)
        .sort((a, b) => a.missing.length - b.missing.length || a.distance - b.distance)
        .map((c) => ({ sucursal: c.branch, distance_km: String(c.distance),
          covered_products_count: selected.length - c.missing.length, total_products_count: selected.length,
          substitutions: c.details,
          productos_faltantes: c.missing.map((i) => ({ id: i.product!.id, nombre: i.product!.nombre, motivo: 'missing' as const })),
        })),
      calidad: {
        fecha_evaluacion: observedAt,
        antiguedad_maxima_dias: 14,
        precios_aptos: selected.length * branches.length,
        precios_vencidos: 0,
        precios_sospechosos: 0,
      },
    }
  },
}

export const mockSeed = { products: mockProducts, cities, branches, supermarkets, substitutionProduct }
