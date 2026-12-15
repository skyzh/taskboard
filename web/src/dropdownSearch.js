export function dropdownSearch(options, previous, key, at) {
  const prefix = previous && at - previous.at < 750 ? previous.text : ''
  const text = prefix + key.toLowerCase()
  const index = options.findIndex(([, label]) => label.toLowerCase().startsWith(text))
  // Leave Space to the focused button unless it continues a matching name.
  if (key === ' ' && (!prefix || index < 0)) return null
  return { text, at, index }
}
