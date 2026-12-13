import { queryPath } from './data.js'

export function graphPath(project, entry, cursor) {
  return queryPath('/knowledge/graph', entry
    ? { project, entry, after: cursor }
    : { project, progressive: true, cursor })
}

export function appendGraph(previous, page) {
  const nodes = new Map((previous?.nodes ?? []).map(node => [node.id, node]))
  for (const node of page.nodes) nodes.set(node.id, node)
  const edges = new Map()
  for (const edge of [...(previous?.edges ?? []), ...page.edges]) {
    edges.set([edge.from, edge.to, edge.type].join(':'), edge)
  }
  return { ...page, nodes: [...nodes.values()], edges: [...edges.values()] }
}
