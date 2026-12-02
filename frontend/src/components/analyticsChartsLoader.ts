export function loadAnalyticsCharts() {
  return import('./AnalyticsCharts').then((module) => ({
    default: module.AnalyticsCharts,
  }))
}

export function preloadAnalyticsCharts(): Promise<void> {
  return loadAnalyticsCharts().then(() => undefined)
}
