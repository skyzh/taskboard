export const defaultPreviewLimit = 3
export const previewLimits = Array.from({ length: 10 }, (_, index) => index + 1)

export function readPreviewLimit(key) {
  try {
    const saved = window.localStorage.getItem(key)
    return previewLimits.find(limit => String(limit) === saved) ?? defaultPreviewLimit
  } catch {
    return defaultPreviewLimit
  }
}
