export const pageSize = 20

export function identityOptions(people, label) {
  const options = people.map(person => ({ id: person.id, text: label(person) }))
  const seen = new Set()
  const duplicates = new Set()
  for (const { text } of options) {
    if (seen.has(text)) duplicates.add(text)
    seen.add(text)
  }
  return options.map(option => duplicates.has(option.text)
    ? { ...option, text: `${option.text} · ${option.id}` } : option)
}

export function identityPage(options, value, query, offset) {
  const term = query.trim().toLowerCase()
  const matches = options.filter(({ text, id }) =>
    text.toLowerCase().includes(term) || id.toLowerCase().includes(term))
  const start = offset < matches.length ? offset : 0
  const rows = matches.slice(start, start + pageSize)
  const selected = options.find(item => item.id === value)
  if (selected && !rows.includes(selected)) rows.unshift(selected)
  return { rows, selected, start, total: matches.length }
}
