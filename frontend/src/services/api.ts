import { mockApi } from '@/data/mock-data'
import type {
  Category,
  City,
  CurrentPrice,
  DataClient,
  Paginated,
  PriceFilters,
  PriceRecoveryRequest,
  PriceRecoveryResponse,
  Product,
  ProductSearchFilters,
  LiveRefreshRequest,
  LiveRefreshResponse,
  RankingRequest,
  RankingResponse,
  ScrapingSource,
  Supermarket,
  Branch,
  SubstitutionCandidate,
  UnpricedSubstitutionCandidate,
  SuggestionsResponse,
} from '@/types'

const baseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://127.0.0.1:8000'
const isMockMode = (import.meta.env.VITE_API_MODE ?? 'mock') !== 'live'

interface BackendPagination {
  page?: number
  page_size?: number
  count?: number
  total?: number
}

interface BackendPaginated<T> {
  items: T[]
  pagination?: BackendPagination
  count?: number
}

interface BackendProduct {
  image_url?: string | null
  id: string
  normalized_name: string
  category_id: string | null
  category_name?: string | null
  brand_id: string | null
  brand_name?: string | null
  unit_measure: string | null
  net_content: string | null
  internal_code: string | null
}

interface BackendCategory {
  id: string
  name: string
}

interface BackendCity {
  id: string
  province_id: string
  province_name?: string | null
  name: string
  latitude: string | null
  longitude: string | null
}

interface BackendSupermarket {
  id: string
  name: string
}

interface BackendBranch {
  id: string
  supermarket_id: string
  supermarket_name?: string | null
  city_id: string
  city_name?: string | null
  name: string
  address: string
  latitude: string
  longitude: string
  coordinates_verified: boolean
  coordinate_source: string | null
}

interface BackendPrice {
  id: string
  product_source_id: string
  product_id?: string | null
  product_name?: string | null
  product_source_name?: string | null
  branch_id: string
  branch_name?: string | null
  branch_address?: string | null
  supermarket_id?: string | null
  supermarket_name?: string | null
  city_id?: string | null
  city_name?: string | null
  amount: string
  currency: string
  observed_at: string
  available: boolean
  promotion: boolean
  quality_status: 'fresh' | 'stale' | 'suspect'
  quality_reason: string | null
  age_days: number
}

interface BackendScrapingSource {
  id: string
  supermarket_id: string
  name: string
  scraper_key: string
  branch_id: string | null
  active: boolean
}

interface BackendLiveRefreshResponse {
  results: Array<{
    source_id: string
    source_name: string
    duration_ms: number
    error_message: string | null
    skipped?: boolean
    skip_reason?: string | null
    run: {
      status: string
      items_scraped: number
    }
    load: {
      loaded: number
      rejected: number
    } | null
  }>
}

interface BackendRankingBranch {
  id: string
  supermarket_id: string
  supermarket_name: string
  city_id: string
  name: string
  address: string
  latitude: string
  longitude: string
}

interface BackendRankingResponse {
  weights: { price: string; distance: string }
  observed_at: string | null
  quality: {
    evaluated_at: string
    max_price_age_days: number
    eligible_price_count: number
    stale_excluded_count: number
    suspect_excluded_count: number
  }
  ranking: Array<{
    basket_type?: 'original' | 'substituted'
    has_outdated_prices?: boolean
    substitutions?: SubstitutionCandidate[]
    position: number
    branch: BackendRankingBranch
    total_cost: string
    distance_km: string
    saving: string
    score: string
    missing_products_count: number
  }>
  incomplete_branches: Array<{
    distance_km?: string
    covered_products_count?: number
    total_products_count?: number
    substitutions?: Array<SubstitutionCandidate | UnpricedSubstitutionCandidate>
    branch: BackendRankingBranch
    missing_products: Array<{
      id: string
      normalized_name: string
      reason: 'missing' | 'stale' | 'suspect'
    }>
  }>
}

const request = async <T>(path: string, init?: RequestInit): Promise<T> => {
  const response = await fetch(`${baseUrl}${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  })
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { detail?: unknown; error?: { message?: string } }
      | null
    const detailMessage = typeof body?.detail === 'string' ? body.detail
      : body?.detail && typeof body.detail === 'object' && 'message' in body.detail
        ? String(body.detail.message) : null
    throw new Error(
      body?.error?.message ??
        detailMessage ??
        `No se pudo completar la solicitud (${response.status}).`,
    )
  }
  return response.json() as Promise<T>
}

const queryString = (values: Record<string, string | string[] | undefined>) => {
  const query = new URLSearchParams()
  Object.entries(values).forEach(([key, value]) => {
    if (Array.isArray(value)) value.forEach((item) => item && query.append(key, item))
    else if (value) query.set(key, value)
  })
  const serialized = query.toString()
  return serialized ? `?${serialized}` : ''
}

const toPagination = <T>(payload: BackendPaginated<T>): Paginated<T> => ({
  items: payload.items,
  pagination: {
    page: payload.pagination?.page ?? 1,
    page_size: payload.pagination?.page_size ?? payload.items.length,
    total: payload.pagination?.total ?? payload.pagination?.count ?? payload.count ?? payload.items.length,
  },
})

const mapProduct = (product: BackendProduct): Product => ({
  image_url: product.image_url,
  id: product.id,
  nombre: product.normalized_name,
  marca: product.brand_name ?? product.brand_id,
  categoria: product.category_name ?? product.category_id,
  unidad_medida: product.unit_measure,
  contenido_neto: product.net_content,
  codigo_interno: product.internal_code,
})

const mapCategory = (category: BackendCategory): Category => ({
  id: category.id,
  nombre: category.name,
})

const mapCity = (city: BackendCity): City => ({
  id: city.id,
  nombre: city.name,
  provincia: city.province_name ?? city.province_id,
  latitud: city.latitude === null ? null : Number(city.latitude),
  longitud: city.longitude === null ? null : Number(city.longitude),
})

const mapSupermarket = (supermarket: BackendSupermarket): Supermarket => ({
  id: supermarket.id,
  nombre: supermarket.name,
})

const mapBranch = (
  branch: BackendBranch,
  supermarkets: Supermarket[] = [],
  cities: City[] = [],
): Branch => {
  const supermarket = supermarkets.find((item) => item.id === branch.supermarket_id)
  const city = cities.find((item) => item.id === branch.city_id)
  return {
    id: branch.id,
    supermercado_id: branch.supermarket_id,
    nombre: branch.name,
    direccion: branch.address,
    supermercado: branch.supermarket_name ?? supermarket?.nombre ?? branch.supermarket_id,
    ciudad: branch.city_name ?? city?.nombre ?? branch.city_id,
    latitud: Number(branch.latitude),
    longitud: Number(branch.longitude),
    coordenadas_verificadas: branch.coordinates_verified,
    fuente_coordenadas: branch.coordinate_source,
  }
}

const mapRankingBranch = (branch: BackendRankingBranch, cities: City[] = []): Branch => {
  const city = cities.find((item) => item.id === branch.city_id)
  return {
    id: branch.id,
    supermercado_id: branch.supermarket_id,
    nombre: branch.name,
    direccion: branch.address,
    supermercado: branch.supermarket_name,
    ciudad: city?.nombre ?? branch.city_id,
    latitud: Number(branch.latitude),
    longitud: Number(branch.longitude),
    coordenadas_verificadas: true,
    fuente_coordenadas: null,
  }
}

const fetchCatalogProducts = async (query = '', filters: ProductSearchFilters = {}) => {
  const payload = await request<BackendPaginated<BackendProduct>>(
    `/api/v1/catalog/products${queryString({
      q: query,
      city_id: filters.cityId,
      source_ids: filters.sourceIds,
      branch_ids: filters.branchIds,
    })}`,
  )
  return toPagination({ ...payload, items: payload.items.map(mapProduct) })
}

const fetchCategories = async () => {
  const payload = await request<{ items: BackendCategory[] }>('/api/v1/catalog/categories')
  return { items: payload.items.map(mapCategory) }
}

const fetchCities = async () => {
  const payload = await request<{ items: BackendCity[] }>('/api/v1/locations/cities')
  return { items: payload.items.map(mapCity) }
}

const fetchSupermarkets = async () => {
  const payload = await request<{ items: BackendSupermarket[] }>('/api/v1/supermarkets')
  return { items: payload.items.map(mapSupermarket) }
}

const fetchBranches = async (cityId?: string, supermarketId?: string) => {
  const [branchPayload, cityPayload, supermarketPayload] = await Promise.all([
    request<BackendPaginated<BackendBranch>>(
      `/api/v1/branches${queryString({ city_id: cityId, supermarket_id: supermarketId, page_size: '100' })}`,
    ),
    fetchCities(),
    fetchSupermarkets(),
  ])
  const allBranches = [...branchPayload.items]
  const total = branchPayload.pagination?.total ?? branchPayload.count ?? allBranches.length
  for (let page = 2; allBranches.length < total; page++) {
    const next = await request<BackendPaginated<BackendBranch>>(
      `/api/v1/branches${queryString({ city_id: cityId, supermarket_id: supermarketId, page_size: '100', page: String(page) })}`,
    )
    if (!next.items.length) break
    allBranches.push(...next.items)
  }
  return toPagination({
    ...branchPayload,
    items: allBranches.map((branch) =>
      mapBranch(branch, supermarketPayload.items, cityPayload.items),
    ),
    pagination: { page: 1, page_size: allBranches.length, total },
  })
}

const fetchCurrentPrices = async (filters: PriceFilters = {}) => {
  const [pricePayload, branchPayload, productPayload] = await Promise.all([
    request<BackendPaginated<BackendPrice>>(
      `/api/v1/prices/current${queryString({
        product_id: filters.productId,
        city_id: filters.cityId,
        branch_id: filters.branchId,
        supermarket_id: filters.supermarketId,
      })}`,
    ),
    fetchBranches(filters.cityId, filters.supermarketId),
    fetchCatalogProducts(),
  ])
  const branchesById = new Map(branchPayload.items.map((branch) => [branch.id, branch]))
  const product = productPayload.items.find((item) => item.id === filters.productId)
  return toPagination({
    ...pricePayload,
    items: pricePayload.items.map((price): CurrentPrice => {
      const branch = branchesById.get(price.branch_id)
      return {
        id: price.id,
        productId: price.product_id ?? filters.productId ?? null,
        producto: price.product_name ?? product?.nombre ?? price.product_source_id,
        producto_fuente: price.product_source_name ?? price.product_source_id,
        sucursal: price.branch_name ?? branch?.nombre ?? price.branch_id,
        direccion: price.branch_address ?? branch?.direccion ?? '',
        supermercado: price.supermarket_name ?? branch?.supermercado ?? '',
        ciudad: price.city_name ?? branch?.ciudad ?? '',
        precio: price.amount,
        moneda: price.currency,
        fecha_relevamiento: price.observed_at,
        disponible: price.available,
        promocion: price.promotion,
        calidad: price.quality_status,
        motivo_calidad: price.quality_reason,
        antiguedad_dias: price.age_days,
      }
    }),
  })
}

const fetchScrapingSources = async (): Promise<{ items: ScrapingSource[] }> => {
  const payload = await request<{ items: BackendScrapingSource[] }>('/api/v1/ingestion/sources')
  return {
    items: payload.items.map((source) => ({
      id: source.id,
      supermarketId: source.supermarket_id,
      nombre: source.name,
      scraperKey: source.scraper_key,
      branchId: source.branch_id,
      active: source.active,
    })),
  }
}

const refreshPrices = async (refreshRequest: LiveRefreshRequest): Promise<LiveRefreshResponse> => {
  const payload = await request<BackendLiveRefreshResponse>(
    '/api/v1/ingestion/sources/refresh-concurrently',
    {
      method: 'POST',
      body: JSON.stringify(refreshRequest),
    },
  )
  return {
    results: payload.results.map((result) => ({
      sourceId: result.source_id,
      sourceName: result.source_name,
      status: result.run.status,
      durationMs: result.duration_ms,
      scraped: result.run.items_scraped,
      loaded: result.load?.loaded ?? 0,
      rejected: result.load?.rejected ?? 0,
      errorMessage: result.error_message,
      skipped: result.skipped ?? false,
      skipReason: result.skip_reason ?? null,
    })),
  }
}

const fetchRanking = async (rankingRequest: RankingRequest): Promise<RankingResponse> => {
  const [payload, cityPayload] = await Promise.all([
    request<BackendRankingResponse>('/api/v1/decisions/ranking', {
      method: 'POST',
      body: JSON.stringify(rankingRequest),
    }),
    fetchCities(),
  ])
  const city = cityPayload.items.find((item) => item.id === rankingRequest.city_id)
  const usesUserLocation =
    rankingRequest.origin_latitude !== undefined &&
    rankingRequest.origin_longitude !== undefined
  return {
    origen: {
      id: usesUserLocation ? null : rankingRequest.city_id,
      nombre: usesUserLocation ? 'Tu ubicación' : (city?.nombre ?? rankingRequest.city_id),
      latitud: usesUserLocation ? rankingRequest.origin_latitude! : (city?.latitud ?? 0),
      longitud: usesUserLocation ? rankingRequest.origin_longitude! : (city?.longitud ?? 0),
      fuente: usesUserLocation ? 'user' : 'city',
    },
    pesos: {
      precio: payload.weights.price,
      distancia: payload.weights.distance,
    },
    fecha_relevamiento: payload.observed_at,
    calidad: {
      fecha_evaluacion: payload.quality.evaluated_at,
      antiguedad_maxima_dias: payload.quality.max_price_age_days,
      precios_aptos: payload.quality.eligible_price_count,
      precios_vencidos: payload.quality.stale_excluded_count,
      precios_sospechosos: payload.quality.suspect_excluded_count,
    },
    ranking: payload.ranking.map((item) => ({
      basket_type: item.basket_type ?? 'original',
      has_outdated_prices: item.has_outdated_prices ?? false,
      substitutions: item.substitutions ?? [],
      posicion: item.position,
      sucursal: mapRankingBranch(item.branch, cityPayload.items),
      total: item.total_cost,
      distancia_km: item.distance_km,
      ahorro: item.saving,
      puntaje: item.score,
    })),
    incomplete: payload.incomplete_branches.map((item) => ({
      distance_km: item.distance_km,
      covered_products_count: item.covered_products_count,
      total_products_count: item.total_products_count,
      substitutions: item.substitutions ?? [],
      sucursal: mapRankingBranch(item.branch, cityPayload.items),
      productos_faltantes: item.missing_products.map((product) => ({
        id: product.id,
        nombre: product.normalized_name,
        motivo: product.reason,
      })),
    })),
  }
}

const liveApi: DataClient = {
  recoverProductPrices: async (payload: PriceRecoveryRequest): Promise<PriceRecoveryResponse> => {
    const result = await request<{
      available_product_ids: string[]
      missing_product_ids: string[]
      attempted_product_ids: string[]
      refresh: BackendLiveRefreshResponse
    }>('/api/v1/ingestion/prices/recover', { method: 'POST', body: JSON.stringify(payload) })
    return {
      availableProductIds: result.available_product_ids,
      missingProductIds: result.missing_product_ids,
      attemptedProductIds: result.attempted_product_ids,
      errors: result.refresh.results.flatMap((item) => item.error_message ? [item.error_message] : []),
    }
  },
  substitutions: (payload) => request<SuggestionsResponse>('/api/v1/decisions/substitutions', {
    method: 'POST', body: JSON.stringify(payload),
  }),
  health: () => request('/health'),
  products: fetchCatalogProducts,
  categories: fetchCategories,
  cities: fetchCities,
  supermarkets: fetchSupermarkets,
  branches: fetchBranches,
  currentPrices: fetchCurrentPrices,
  scrapingSources: fetchScrapingSources,
  refreshPrices,
  ranking: fetchRanking,
}

export const api = isMockMode ? mockApi : liveApi
export const apiMode = isMockMode ? 'mock' : 'live'
