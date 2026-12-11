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

export function graphNodeKey(node, showKeys) {
  return showKeys || node.type === 'ticket' ? `${node.id} ` : ''
}

export async function mountKnowledgeGraph(host, data, { signal, links, reduceMotion }) {
  const records = data.center ? [data.center, ...data.nodes] : data.nodes
  const nodes = records.map(record => ({
    ...record, degree: 0, element: links.get(record.id),
  }))
  const byId = new Map(nodes.map(node => [node.id, node]))
  const labelRows = new Map()
  const edges = data.edges.map(({ from, to, label, incoming, directed }) => {
    const source = byId.get(from)
    const target = byId.get(to)
    source.degree += 1
    target.degree += 1
    const labelRow = labelRows.get(to) ?? 0
    if (label) labelRows.set(to, labelRow + 1)
    return { source, target, label, incoming, directed, labelRow }
  })
  const radius = node => 2 + Math.sqrt(node.degree)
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
  canvas.setAttribute('aria-hidden', 'true')
  const stage = new Container()
  const regularEdges = new Graphics()
  const activeEdges = new Graphics()
  const circles = new Container()
  const labels = new Container()
  const keyboardRing = new Graphics()
  stage.addChild(regularEdges, activeEdges, circles, keyboardRing, labels)
  app.stage.addChild(stage)

  for (const node of nodes) {
    node.circle = new Graphics().circle(0, 0, radius(node))
    if (node.id === data.center?.id) node.circle.fill(color('current'))
    else if (node.type === 'ticket') node.circle.fill(color('background')).stroke({ color: color('ring'), width: 2 })
    else node.circle.fill(color('neighbor'))
    circles.addChild(node.circle)
  }

  const simulation = forceSimulation(nodes)
    .force('charge', forceManyBody().strength(-50))
    .force('center', forceCenter().strength(0.3))
    .force('link', forceLink(edges).distance(data.showKeys ? Math.min(width * 0.27, 105) : 30))
    .force('collide', forceCollide().radius(node => data.showKeys ? Math.max(radius(node), 14) : radius(node)).iterations(3))
  if (!data.center) simulation.force('radial', forceRadial(Math.min(width, height) * 0.4).strength(0.2))
  let transform = zoomIdentity
  let hovered = null
  let focused = null
  let dragging = false
  let frame = 0
  let gestureStart

  function makeLabel(text) {
    const label = new Text({
      text,
      style: { fontSize: data.showKeys ? 12 : 9, fill: color('text'), fontFamily: 'system-ui' },
      resolution: Math.min(4, (window.devicePixelRatio || 1) * 2),
    })
    label.anchor.set(0.5, 1.2)
    labels.addChild(label)
    return label
  }

  function render() {
    frame = 0
    if (signal.aborted || !host.isConnected) return
    const active = hovered ?? focused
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
    const zoomOpacity = Math.max((transform.k - 1) / 3.75, 0)
    for (const node of nodes) {
      const x = node.x + middleX
      const y = node.y + middleY
      node.circle.position.set(x, y)
      if (node.element) {
        node.element.style.left = `${transform.applyX(x)}px`
        node.element.style.top = `${transform.applyY(y)}px`
      }
      if (node === focused) keyboardRing.circle(x, y, radius(node) + 3).stroke({ width: 1, color: color('current') })
      const alpha = node === active || data.showKeys ? 1 : zoomOpacity
      if (alpha > 0) {
        const text = data.showKeys && node !== active ? node.id : (node.fullLabel ??=
          node.element?.querySelector('[data-graph-title]').textContent || graphNodeKey(node, data.showKeys) + node.title)
        const label = node.label ??= makeLabel(text)
        if (label.text !== text) label.text = text
        label.position.set(x, y)
        label.alpha = alpha
        label.visible = true
      } else if (node.label) node.label.visible = false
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
    transform = event.transform
    stage.scale.set(transform.k)
    stage.position.set(transform.x, transform.y)
    redraw()
  })
  const dragBehavior = drag().container(canvas).subject(event => hit(event.x, event.y))
    .clickDistance(4)
    .on('start', event => {
      const node = event.subject
      gestureStart = [event.x, event.y, performance.now()]
      node.fx = node.x
      node.fy = node.y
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
      node.fx = null
      node.fy = null
      dragging = false
      if (!event.active) simulation.alphaTarget(0)
      if (Math.hypot(event.x - gestureStart[0], event.y - gestureStart[1]) < 4 && performance.now() - gestureStart[2] < 500) {
        node.element?.click()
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
    selection.call(zoomBehavior.transform, zoomIdentity)
    redraw()
  })
  resize.observe(host)
  if (reduceMotion) simulation.stop().tick(300)
  else simulation.on('tick', redraw)
  redraw()

  return {
    focus(id) { focused = byId.get(id) ?? null; redraw() },
    zoomBy(factor) { selection.call(zoomBehavior.scaleBy, factor) },
    resetZoom() { selection.call(zoomBehavior.transform, zoomIdentity) },
    destroy() {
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
