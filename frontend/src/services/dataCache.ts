interface CacheEntry {
  value: unknown
  updatedAt: number
  request: Promise<unknown> | null
}

const cache = new Map<string, CacheEntry>()
const DEFAULT_TTL_MS = 30_000

export function getCachedData<T>(key: string): T | undefined {
  return cache.get(key)?.value as T | undefined
}

export function fetchCachedData<T>(
  key: string,
  fetcher: () => Promise<T>,
  forceRefresh = false,
): Promise<T> {
  const entry = cache.get(key) ?? {
    value: undefined,
    updatedAt: 0,
    request: null,
  }
  cache.set(key, entry)

  if (entry.request) return entry.request as Promise<T>
  if (
    !forceRefresh &&
    entry.value !== undefined &&
    Date.now() - entry.updatedAt < DEFAULT_TTL_MS
  ) {
    return Promise.resolve(entry.value as T)
  }

  const request = fetcher()
    .then((value) => {
      entry.value = value
      entry.updatedAt = Date.now()
      return value
    })
    .finally(() => {
      entry.request = null
    })
  entry.request = request
  return request
}

export function setCachedData<T>(key: string, value: T): void {
  cache.set(key, { value, updatedAt: Date.now(), request: null })
}

export function invalidateCachedData(key: string): void {
  cache.delete(key)
}

export function invalidateCachedDataByPrefix(prefix: string): void {
  for (const key of cache.keys()) {
    if (key.startsWith(prefix)) cache.delete(key)
  }
}
