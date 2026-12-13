import { relationshipLabels } from './relationshipKinds.js'
// Force layout and Pixi drawing adapted from Quartz Graph View, MIT licensed.
// https://github.com/quartz-community/graph/blob/340e689ee9dec817103a0571330a264c9088eeaa/src/components/scripts/graph.inline.ts
// Copyright (c) 2026 Quartz Community. See ../public/assets/licenses/quartz-graph.LICENSE.
import { drag, forceCenter, forceCollide, forceLink, forceManyBody, forceRadial, forceSimulation, pointer, select, zoom, zoomIdentity } from 'd3'
import { Application, Container, Graphics, Text } from 'pixi.js'
// Use Pixi's static shader and uniform code under the board's script policy.
import 'pixi.js/unsafe-eval'

function numberColor(style, name) {
  return Number.parseInt(style.getPropertyValue(`--graph-${name}`).trim().slice(1), 16)
}

export async function mountKnowledgeGraph(host, data, { signal, links, reduceMotion, fit, globalView }) {
  const nodes = []
  const edges = []
  const byId = new Map()
  const labelRows = new Map()
  function include(graph) {
    const records = graph.center ? [graph.center, ...graph.nodes] : graph.nodes
    for (const record of records.slice(nodes.length)) {
      const node = {
        ...record, degree: 0, element: links.get(record.id),
        ...(record.id === graph.center?.id && { fx: 0, fy: 0 }),
      }
      nodes.push(node)
      byId.set(node.id, node)
    }
    for (let { from, to, type, label, incoming, directed } of graph.edges.slice(edges.length)) {
      if (relationshipLabels[type]) {
        label = relationshipLabels[type][0]
        directed = type !== 'related_to'
      }
      const source = byId.get(from)
      const target = byId.get(to)
      source.degree += 1
      target.degree += 1
      const labelRow = labelRows.get(to) ?? 0
      if (label) labelRows.set(to, labelRow + 1)
      edges.push({ source, target, label, incoming, directed, labelRow })
    }
  }
  include(data)
  const radius = node => (globalView ? 3 : 2) + Math.sqrt(node.degree)
  const style = getComputedStyle(host)
  const color = name => numberColor(style, name)
  const size = () => [host.clientWidth, host.clientHeight]
  let [width, height] = size()
  const app = new Application()
  await app.init({
    width, height, antialias: true, backgroundAlpha: 0,
    resolution: window.devicePixelRatio || 1, autoDensity: true, autoStart: false,
    preference: ['webgl', 'canvas'], eventMode: 'none',
  })
  if (signal.aborted) {
    app.destroy(true, { children: true })
    return null
  }
  const canvas = app.canvas
  host.append(canvas)
  const title = document.createElement('div')
  if (globalView) {
    title.className = 'global-node-title'
    title.setAttribute('aria-hidden', 'true')
    host.append(title)
  }
  canvas.setAttribute('aria-hidden', 'true')
  const stage = new Container()
  const regularEdges = new Graphics()
  const activeEdges = new Graphics()
  const circles = new Container()
  const labels = new Container()
  const keyboardRing = new Graphics()
  stage.addChild(regularEdges, activeEdges, circles, keyboardRing, labels)
  app.stage.addChild(stage)

  function drawNodes() {
    for (const node of nodes) {
      node.circle ??= circles.addChild(new Graphics())
      node.circle.clear().circle(0, 0, radius(node))
      if (node.id === data.center?.id) node.circle.fill(color('current'))
      else if (node.type === 'ticket') node.circle.fill(color('background')).stroke({ color: color('ring'), width: 2 })
      else node.circle.fill(color('neighbor'))
    }
  }
  drawNodes()

  const simulation = forceSimulation(nodes)
    .force('charge', forceManyBody().strength(-50))
    .force('link', forceLink(edges).distance(fit ? Math.min(width * 0.27, 105) : 38))
    .force('collide', forceCollide().radius(node => Math.max(radius(node), 16)).iterations(3))
  if (!data.center) simulation.force('center', forceCenter().strength(0.3))
    .force('radial', forceRadial(Math.min(width, height) * 0.4).strength(0.2))
  let userZoom = false
  let transform = zoomIdentity
  let tapped = null
  let hovered = null
  let focused = null
  let dragging = false
  let frame = 0
  let gestureStart

  function makeLabel(text) {
    const label = new Text({
      text,
      style: {
        fontSize: fit ? 12 : 10, fill: color('text'), fontFamily: 'system-ui',
        ...(globalView && { stroke: { color: color('background'), width: 3 } }),
      },
      resolution: Math.min(4, (window.devicePixelRatio || 1) * 2),
    })
    label.anchor.set(0.5, 1.2)
    labels.addChild(label)
    return label
  }

  function render() {
    frame = 0
    if (signal.aborted || !host.isConnected) return
    const active = hovered ?? focused ?? tapped
    const middleX = width / 2
    const middleY = height / 2
    regularEdges.clear()
    activeEdges.clear()
    keyboardRing.clear()
    for (const edge of edges) {
      const { source, target } = edge
      const graphic = active === source || active === target ? activeEdges : regularEdges
      graphic.moveTo(source.x + middleX, source.y + middleY).lineTo(target.x + middleX, target.y + middleY)
      const x = (source.x + target.x) / 2 + middleX
      const y = (source.y + target.y) / 2 + middleY
      if (edge.directed) {
        const angle = Math.atan2(target.y - source.y, target.x - source.x) + (edge.incoming ? Math.PI : 0)
        graphic.moveTo(x - 5 * Math.cos(angle - 0.55), y - 5 * Math.sin(angle - 0.55))
          .lineTo(x, y)
          .lineTo(x - 5 * Math.cos(angle + 0.55), y - 5 * Math.sin(angle + 0.55))
      }
      if (edge.label && active === target) {
        edge.text ??= makeLabel(edge.label)
        edge.text.position.set(x, y - 3 - edge.labelRow * 13)
        edge.text.visible = true
      } else if (edge.text) edge.text.visible = false
    }
    regularEdges.stroke({ width: 1, color: color('line'), alpha: active ? 0.2 : 1 })
    activeEdges.stroke({ width: 1, color: color('neighbor') })
    // Reserve visible node positions first, then draw only labels that fit
    // between them. Zooming in naturally reveals more names.
    const occupied = new Set()
    if (globalView) {
      for (const node of nodes) {
        occupied.add(Math.floor(transform.applyX(node.x + middleX) / 8) + ':' +
          Math.floor(transform.applyY(node.y + middleY) / 8))
      }
      title.hidden = !active
      if (active) title.textContent = active.element?.querySelector('[data-graph-title]').textContent || `${active.id} ${active.title}`
    }
    for (const node of nodes) {
      const x = node.x + middleX
      const y = node.y + middleY
      node.circle.position.set(x, y)
      if (node.element) {
        node.element.style.left = `${transform.applyX(x)}px`
        node.element.style.top = `${transform.applyY(y)}px`
      }
      if (node === focused) keyboardRing.circle(x, y, radius(node) + 3).stroke({ width: 1, color: color('current') })
      const text = !globalView && node === active ? (node.fullLabel ??=
        node.element?.querySelector('[data-graph-title]').textContent || `${node.id} ${node.title}`) : node.id
      const label = node.label ??= makeLabel(text)
      if (label.text !== text) label.text = text
      if (globalView) {
        const screenX = transform.applyX(x)
        const top = transform.applyY(y) - Math.max(radius(node) * transform.k, 4) - 23
        label.scale.set(1 / transform.k)
        const half = label.width * transform.k / 2 + 3
        label.visible = screenX > half && screenX < width - half && top > 0 && top < height
        const cells = []
        for (let i = Math.floor((screenX - half) / 8); label.visible && i <= (screenX + half) / 8; i++) {
          for (let j = Math.floor(top / 8); j <= (top + 20) / 8; j++) {
            const cell = i + ':' + j
            if (node.id !== data.center?.id && occupied.has(cell)) label.visible = false
            cells.push(cell)
          }
        }
        if (label.visible) for (const cell of cells) occupied.add(cell)
        label.position.set(x, transform.invertY(top))
        label.anchor.set(0.5, 0)
      } else {
        label.position.set(x, y)
        label.scale.set(Math.max(1, Math.min(transform.k, 1.5)) / transform.k)
      }
    }
    app.render()
  }

  function redraw() {
    if (!frame) frame = requestAnimationFrame(render)
  }

  function hit(x, y) {
    return simulation.find(transform.invertX(x) - width / 2, transform.invertY(y) - height / 2,
      Math.max(6, 14 / transform.k)) ?? null
  }

  function hover(event) {
    if (dragging) return
    hovered = hit(...pointer(event, canvas))
    canvas.style.cursor = hovered ? 'pointer' : ''
    redraw()
  }

  function clearHover() {
    hovered = null
    redraw()
  }

  const selection = select(canvas)
  const zoomBehavior = zoom().extent(() => [[0, 0], size()]).scaleExtent([0.25, 4]).on('zoom', event => {
    if (event.sourceEvent) userZoom = true
    transform = event.transform
    stage.scale.set(transform.k)
    stage.position.set(transform.x, transform.y)
    redraw()
  })

  function resetZoom() {
    userZoom = false
    tapped = null
    hovered = null
    let next = zoomIdentity
    if (fit) {
      const horizontal = Math.max(1, ...nodes.map(node => Math.abs(node.x)))
      const vertical = Math.max(1, ...nodes.map(node => Math.abs(node.y)))
      const scale = Math.max(0.25, Math.min(2.5, (width / 2 - 36) / horizontal, (height / 2 - 42) / vertical))
      next = next.translate(width / 2, height / 2).scale(scale).translate(-width / 2, -height / 2)
    }
    selection.call(zoomBehavior.transform, next)
  }
  function append(graph) {
    // Keep the old layout fixed while D3 positions just the incoming records.
    const fixed = nodes.filter(node => node.fx == null)
    for (const node of fixed) {
      node.fx = node.x
      node.fy = node.y
    }
    include(graph)
    drawNodes()
    simulation.nodes(nodes).alpha(0.5).stop().tick(90)
    for (const node of fixed) {
      node.fx = null
      node.fy = null
    }
    if (!userZoom) resetZoom()
    redraw()
  }

  const dragBehavior = drag().container(canvas).subject(event => hit(event.x, event.y))
    .clickDistance(4)
    .on('start', event => {
      const node = event.subject
      gestureStart = [event.x, event.y, performance.now()]
      node.fx = node.x
      node.fy = node.y
      userZoom = true
      dragging = true
      hovered = node
      if (!reduceMotion) simulation.alphaTarget(0.3).restart()
      redraw()
    })
    .on('drag', event => {
      const node = event.subject
      node.fx = node.x = node.fx + event.dx / transform.k
      node.fy = node.y = node.fy + event.dy / transform.k
      redraw()
    })
    .on('end', event => {
      const node = event.subject
      if (node.id !== data.center?.id) {
        node.fx = null
        node.fy = null
      }
      dragging = false
      if (!event.active) simulation.alphaTarget(0)
      if (Math.hypot(event.x - gestureStart[0], event.y - gestureStart[1]) < 4 && performance.now() - gestureStart[2] < 500) {
        if (globalView && event.sourceEvent.type === 'touchend' && tapped !== node) tapped = node
        else node.element?.click()
      }
      redraw()
    })
  selection.call(dragBehavior).call(zoomBehavior)
  canvas.addEventListener('pointermove', hover)
  canvas.addEventListener('pointerleave', clearHover)
  const resize = new ResizeObserver(() => {
    const [nextWidth, nextHeight] = size()
    if (nextWidth === width && nextHeight === height) return
    width = nextWidth
    height = nextHeight
    app.renderer.resize(width, height)
    resetZoom()
    redraw()
  })
  resize.observe(host)
  if (reduceMotion || fit) simulation.stop().tick(300)
  else simulation.on('tick', redraw)
  resetZoom()
  redraw()

  return {
    focus(id) { hovered = tapped = null; focused = byId.get(id) ?? null; redraw() },
    append,
    zoomBy(factor) { userZoom = true; selection.call(zoomBehavior.scaleBy, factor) },
    resetZoom,
    destroy() {
      title.remove()
      resize.disconnect()
      simulation.stop()
      cancelAnimationFrame(frame)
      selection.on('.drag', null).on('.zoom', null)
      canvas.removeEventListener('pointermove', hover)
      canvas.removeEventListener('pointerleave', clearHover)
      app.destroy(true, { children: true })
    },
  }
}
