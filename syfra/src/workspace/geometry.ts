export type Rectangle = { x: number; y: number; width: number; height: number }

export const gap = 12
const stackedHeights: Readonly<Record<string, number>> = { wallet: 405 }
export function clamp(n: number, min: number, max: number) {
  return Math.min(max, Math.max(min, n))
}
export function fitRectangle(rect: Rectangle, width: number, height: number): Rectangle {
  const w = clamp(rect.width, Math.min(315, width), width)
  const h = clamp(rect.height, Math.min(255, height), height)
  return { x: clamp(rect.x, 0, width - w), y: clamp(rect.y, 0, height - h), width: w, height: h }
}
export function floatingBounds(rect: Rectangle, width: number, height: number) {
  return fitRectangle(
    {
      x: rect.x * width,
      y: rect.y * height,
      width: rect.width * width,
      height: rect.height * height,
    },
    width,
    height,
  )
}
export function normalize(rect: Rectangle, width: number, height: number): Rectangle {
  return {
    x: rect.x / width,
    y: rect.y / height,
    width: rect.width / width,
    height: rect.height / height,
  }
}

export function tileGeometry<Id extends string>(
  ids: Id[],
  width: number,
  height: number,
  splitX: number,
  splitY: number,
) {
  const tiles: Partial<Record<Id, Rectangle>> = {}
  const bottomColumns = ids.length - 2
  const stacked = width < Math.max(710, bottomColumns * 310 + (bottomColumns - 1) * gap)
  const splitWidth = Math.round(
    clamp(
      (width - gap) * splitX,
      Math.min(310, width * 0.4),
      width - gap - Math.min(295, width * 0.4),
    ),
  )
  const splitHeight = Math.round(
    clamp(
      (height - gap) * splitY,
      Math.min(225, height * 0.4),
      height - gap - Math.min(225, height * 0.4),
    ),
  )
  let canvasHeight = height
  if (ids.length === 1) {
    tiles[ids[0]] = { x: 0, y: 0, width, height }
  } else if (stacked && ids.length > 1) {
    let y = 0
    ids.forEach((id, index) => {
      const h = Math.max(stackedHeights[id] ?? 310, (height - (ids.length - 1) * gap) / ids.length)
      tiles[id] = { x: 0, y, width, height: h }
      y += h + (index === ids.length - 1 ? 0 : gap)
    })
    canvasHeight = y
  } else if (ids.length >= 4) {
    const y = splitHeight + gap
    const x = splitWidth + gap
    tiles[ids[0]] = { x: 0, y: 0, width: splitWidth, height: splitHeight }
    tiles[ids[1]] = { x, y: 0, width: width - x, height: splitHeight }
    if (bottomColumns === 2) {
      tiles[ids[2]] = { x: 0, y, width: splitWidth, height: height - y }
      tiles[ids[3]] = { x, y, width: width - x, height: height - y }
    } else {
      const w = (width - (bottomColumns - 1) * gap) / bottomColumns
      ids.slice(2).forEach((id, i) => {
        tiles[id] = { x: i * (w + gap), y, width: w, height: height - y }
      })
    }
  } else if (ids.length > 1) {
    tiles[ids[0]] = { x: 0, y: 0, width: splitWidth, height }
    const x = splitWidth + gap
    const w = width - x
    tiles[ids[1]] = { x, y: 0, width: w, height: ids.length === 2 ? height : splitHeight }
    if (ids.length === 3) {
      const y = splitHeight + gap
      tiles[ids[2]] = { x, y, width: w, height: height - y }
    }
  }
  return { tiles, stacked, canvasHeight, splitWidth, splitHeight }
}
