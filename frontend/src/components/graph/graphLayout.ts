import type { GraphDocument, GraphEdge, GraphNode } from '../../types'

export interface PositionedGraphNode extends GraphNode {
  x: number
  y: number
  width: number
  height: number
  rank: number
}

export interface PositionedGraphEdge extends GraphEdge {
  sourceNode: PositionedGraphNode
  targetNode: PositionedGraphNode
}

export interface GraphLayout {
  width: number
  height: number
  nodes: PositionedGraphNode[]
  edges: PositionedGraphEdge[]
}

const NODE_WIDTH = 210
const NODE_HEIGHT = 82
const COLUMN_GAP = 48
const ROW_GAP = 70
const PADDING = 36

/** Deterministic fallback layout. The renderer can later swap this module for ELK. */
export function layoutGraph(document: GraphDocument): GraphLayout {
  const nodeById = new Map(document.nodes.map((node) => [node.id, node]))
  const outgoing = new Map<string, string[]>()
  const incoming = new Map<string, number>()
  for (const node of document.nodes) {
    outgoing.set(node.id, [])
    incoming.set(node.id, 0)
  }
  const hierarchyEdges = document.graph_kind === 'system_context'
    ? document.edges.filter((edge) => edge.kind === 'contains')
    : document.edges
  for (const edge of hierarchyEdges) {
    if (!nodeById.has(edge.source) || !nodeById.has(edge.target)) continue
    outgoing.get(edge.source)?.push(edge.target)
    incoming.set(edge.target, (incoming.get(edge.target) ?? 0) + 1)
  }
  for (const targets of outgoing.values()) targets.sort()

  const ranks = new Map<string, number>()
  const visitFrom = (seed: string, initialRank = 0) => {
    const queue: Array<[string, number]> = [[seed, initialRank]]
    while (queue.length) {
      const [id, rank] = queue.shift()!
      if (ranks.has(id)) continue
      ranks.set(id, rank)
      for (const target of outgoing.get(id) ?? []) {
        if (!ranks.has(target)) queue.push([target, rank + 1])
      }
    }
  }

  const seeds = [
    ...document.roots.filter((id) => nodeById.has(id)),
    ...document.nodes.filter((node) => (incoming.get(node.id) ?? 0) === 0).map((node) => node.id),
  ]
  for (const seed of [...new Set(seeds)]) visitFrom(seed)
  for (const node of [...document.nodes].sort((a, b) => a.id.localeCompare(b.id))) visitFrom(node.id)

  const levels = new Map<number, GraphNode[]>()
  for (const node of document.nodes) {
    const rank = ranks.get(node.id) ?? 0
    const level = levels.get(rank) ?? []
    level.push(node)
    levels.set(rank, level)
  }
  for (const level of levels.values()) level.sort((a, b) => a.id.localeCompare(b.id))

  const levelWidth = (level: GraphNode[]) => level.length * NODE_WIDTH + Math.max(0, level.length - 1) * COLUMN_GAP
  const contentWidth = Math.max(NODE_WIDTH, ...[...levels.values()].map(levelWidth))
  const maxRank = Math.max(0, ...levels.keys())
  const positioned: PositionedGraphNode[] = []
  for (const [rank, level] of [...levels.entries()].sort(([a], [b]) => a - b)) {
    const startX = PADDING + (contentWidth - levelWidth(level)) / 2
    level.forEach((node, index) => positioned.push({
      ...node,
      x: startX + index * (NODE_WIDTH + COLUMN_GAP),
      y: PADDING + rank * (NODE_HEIGHT + ROW_GAP),
      width: NODE_WIDTH,
      height: NODE_HEIGHT,
      rank,
    }))
  }

  const positionedById = new Map(positioned.map((node) => [node.id, node]))
  const edges = document.edges.flatMap((edge) => {
    const sourceNode = positionedById.get(edge.source)
    const targetNode = positionedById.get(edge.target)
    return sourceNode && targetNode ? [{ ...edge, sourceNode, targetNode }] : []
  })
  return {
    width: contentWidth + PADDING * 2,
    height: PADDING * 2 + NODE_HEIGHT + maxRank * (NODE_HEIGHT + ROW_GAP),
    nodes: positioned,
    edges,
  }
}

export function edgePath(edge: PositionedGraphEdge): string {
  const { sourceNode: source, targetNode: target } = edge
  if (source.id === target.id || target.y <= source.y) {
    const sx = source.x + source.width
    const sy = source.y + source.height / 2
    const tx = target.x + target.width
    const ty = target.y + target.height / 2
    const bend = Math.max(sx, tx) + 54
    return `M ${sx} ${sy} C ${bend} ${sy}, ${bend} ${ty}, ${tx} ${ty}`
  }
  const sx = source.x + source.width / 2
  const sy = source.y + source.height
  const tx = target.x + target.width / 2
  const ty = target.y
  const middle = (sy + ty) / 2
  return `M ${sx} ${sy} C ${sx} ${middle}, ${tx} ${middle}, ${tx} ${ty}`
}
