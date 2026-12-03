const compactCardHeight = 120
const columnGap = 80
const rowGap = 22
const inset = 32

const ticketId = record => `ticket:${record.key}`

function prerequisite(item) {
  const { kind, target } = item
  if (!target) return null
  switch (kind) {
    case 'ticket':
      return { id: ticketId(target), type: 'ticket', record: target }
    case 'checklist':
      return {
        id: `step:${JSON.stringify([target.key, target.step.position, target.step.label])}`,
        type: 'trigger', record: target,
      }
    case 'question':
      return { id: `human:${target.owner.id}`, type: 'human', record: target.owner }
    case 'agent':
      return { id: `agent:${target.id}`, type: 'agent', record: target }
    case 'external':
      return { id: `external:${item.wait.event_id}`, type: 'trigger', record: target }
    case 'timed':
      return { id: `time:${target.at}`, type: 'trigger', record: target }
    default:
      return null
  }
}

export function dependencyGraph(items, contributors = [], verbose = false) {
  const cardWidth = verbose ? 248 : 230
  const rowHeight = verbose ? 416 : compactCardHeight
  const nodes = new Map()
  const edges = []
  for (const item of items) {
    const id = ticketId(item.source)
    const target = prerequisite(item)
    nodes.set(id, { id, type: 'ticket', record: item.source, waiting: item, target: target?.id })
    if (!target) continue
    if (!nodes.has(target.id)) nodes.set(target.id, target)
    edges.push({ from: target.id, to: id })
  }
  for (const record of contributors) {
    const id = ticketId(record)
    const node = nodes.get(id) || { id, type: 'ticket', record }
    nodes.set(id, { ...node, contributes: true })
  }

  const dependents = new Map()
  const waiting = new Set()
  for (const { from, to } of edges) {
    if (!dependents.has(from)) dependents.set(from, [])
    dependents.get(from).push(to)
    waiting.add(to)
  }

  const positions = new Map()
  const ids = [...nodes.keys()]
  const roots = [...ids.filter(id => !waiting.has(id)), ...ids]
  let nextRow = inset + rowHeight / 2
  let width = cardWidth + inset * 2
  let height = rowHeight + inset * 2
  for (const root of roots) {
    if (positions.has(root)) continue
    const component = []
    const stack = [{ id: root, depth: 0 }]
    while (stack.length) {
      const node = stack.pop()
      if (positions.has(node.id)) continue
      node.children = []
      positions.set(node.id, node)
      if (node.parent) node.parent.children.push(node)
      component.push(node)
      // A cycle keeps its original arrows. Skip its visited node only for layout.
      for (const child of dependents.get(node.id) || []) {
        stack.push({ id: child, depth: node.depth + 1, parent: node })
      }
    }

    for (const node of component.reverse()) {
      if (node.children.length) {
        const first = node.children[0].center
        const last = node.children.at(-1).center
        node.center = (first + last) / 2
      } else {
        node.center = nextRow
        nextRow += rowHeight + rowGap
      }
      node.height = verbose && nodes.get(node.id).waiting ? rowHeight : compactCardHeight
      node.x = inset + node.depth * (cardWidth + columnGap)
      node.y = node.center - node.height / 2
      width = Math.max(width, node.x + cardWidth + inset)
      height = Math.max(height, node.y + node.height + inset)
    }
    nextRow += rowGap
  }

  return {
    nodes: [...nodes.values()].map(node => {
      const { x, y, height } = positions.get(node.id)
      return { ...node, x, y, height }
    }),
    edges: edges.map(edge => ({ ...edge, path: edgePath(positions.get(edge.from), positions.get(edge.to), cardWidth) })),
    width,
    height,
    cardWidth,
    cardHeight: rowHeight,
  }
}

function edgePath(source, target, cardWidth) {
  const fromY = source.center
  const toY = target.center
  if (source.x === target.x) {
    const right = source.x + cardWidth
    if (source === target) {
      return `M ${right} ${fromY + 16} C ${right + 28} ${fromY + 16}, ${right + 28} ${fromY - 16}, ${right + 3} ${fromY - 16}`
    }
    return `M ${right} ${fromY} C ${right + 28} ${fromY}, ${right + 28} ${toY}, ${right + 3} ${toY}`
  }
  const forward = source.x < target.x
  const fromX = forward ? source.x + cardWidth : source.x
  const toX = forward ? target.x - 3 : target.x + cardWidth + 3
  const middle = (fromX + toX) / 2
  return `M ${fromX} ${fromY} C ${middle} ${fromY}, ${middle} ${toY}, ${toX} ${toY}`
}
