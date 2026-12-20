function timeLabel(time, includeSeconds = false) {
  const date = new Date(time)
  const parts = [date.getHours(), date.getMinutes(), date.getSeconds()]
  return parts.slice(0, includeSeconds ? 3 : 2).map((part) => String(part).padStart(2, '0')).join(':')
}

// Keep the axis legible even when the DHT11 repeats one value for several minutes.
function scaleFor(low, high) {
  const span = Math.max(1.5, (high - low) * 1.2)
  const step = [0.5, 1, 2, 2.5, 5, 10, 20, 25, 50].find(n => span <= n * 5) || 100
  const pad = Math.max(step * 0.35, (high - low) * 0.08)
  let min = Math.floor((low - pad) / step) * step
  let max = Math.ceil((high + pad) / step) * step
  while (max - min < step * 4) {
    if (low - min < max - high) min -= step
    else max += step
  }
  return { min, max, rows: Math.round((max - min) / step) }
}

function prepareTrend(points, start, end, smooth) {
  const runs = []
  let run
  let low = Infinity
  let high = -Infinity
  let sum = 0
  let count = 0
  for (const point of points) {
    if (!Number.isFinite(point.time) || !Number.isFinite(point.value) || point.time < start || point.time > end) continue
    if (!run || point.time - run[run.length - 1].time > 30000) {
      run = []
      runs.push(run)
    }
    run.push(point)
    low = Math.min(low, point.value)
    high = Math.max(high, point.value)
    sum += point.value
    count++
  }
  if (!count) return null
  // Symmetric triangular weights, tapering to the actual endpoints at both ends of each run.
  const curves = runs.map(samples => samples.map((sample, i) => {
    const radius = smooth ? Math.min(3, i, samples.length - 1 - i) : 0
    let total = 0
    for (let k = -radius; k <= radius; k++) {
      total += samples[i + k].value * (radius + 1 - Math.abs(k))
    }
    return { time: sample.time, raw: sample.value, value: total / ((radius + 1) ** 2) }
  }))
  return {
    start, end, smooth, curves, count, scale: scaleFor(low, high),
    stats: [low, sum / count, high].map(n => n.toFixed(1)),
  }
}

function dot(ctx, x, y, color) {
  ctx.beginPath()
  ctx.arc(x, y, 4, 0, 2 * Math.PI)
  ctx.fillStyle = color
  ctx.fill()
  ctx.lineWidth = 1.8
  ctx.strokeStyle = '#fffcf7'
  ctx.stroke()
}

function drawTrend(ctx, width, height, model, color, cursor, unit) {
  ctx.clearRect(0, 0, width, height)
  if (!model || width < 100) return null
  const { start, end, curves, scale, smooth } = model
  const { min, max, rows } = scale
  const left = 36
  const right = width - 10
  const top = 14
  const bottom = height - 30
  const x = time => left + (time - start) / (end - start) * (right - left)
  const y = value => bottom - (value - min) / (max - min) * (bottom - top)
  ctx.save()
  ctx.font = '12px sans-serif'
  ctx.fillStyle = '#726f65'
  ctx.strokeStyle = '#dcd9cf'
  ctx.setLineDash([3, 4])
  ctx.lineWidth = 0.8
  ctx.textAlign = 'right'
  ctx.textBaseline = 'middle'
  for (let i = 0; i <= rows; i++) {
    const v = min + (max - min) * i / rows
    ctx.fillText(String(v), left - 8, y(v))
    ctx.beginPath()
    ctx.moveTo(left, y(v))
    ctx.lineTo(right, y(v))
    ctx.stroke()
  }
  ctx.setLineDash([])
  ctx.textBaseline = 'top'
  const columns = width < 300 ? 3 : 4
  for (let i = 0; i <= columns; i++) {
    const t = start + (end - start) * i / columns
    ctx.textAlign = i === 0 ? 'left' : i === columns ? 'right' : 'center'
    ctx.fillText(timeLabel(t), x(t), bottom + 10)
  }

  const fill = ctx.createLinearGradient(0, top, 0, bottom)
  const rgb = color === '#ba4d21' ? '186,77,33' : '17,98,72'
  fill.addColorStop(0, 'rgba(' + rgb + ',0.26)')
  fill.addColorStop(1, 'rgba(' + rgb + ',0.01)')
  ctx.lineJoin = 'round'
  ctx.lineCap = 'round'
  let selected
  for (const points of curves) {
    const first = points[0]
    const last = points[points.length - 1]
    ctx.beginPath()
    ctx.moveTo(x(first.time), y(first.value))
    for (let i = 0; i < points.length; i++) {
      const p = points[i]
      if (cursor != null && (!selected || Math.abs(x(p.time) - cursor) < Math.abs(x(selected.time) - cursor))) selected = p
      if (!i) continue
      const prev = points[i - 1]
      if (smooth && x(p.time) - x(prev.time) > 3) {
        const mid = (x(prev.time) + x(p.time)) / 2
        ctx.bezierCurveTo(mid, y(prev.value), mid, y(p.value), x(p.time), y(p.value))
      } else ctx.lineTo(x(p.time), y(p.value))
    }
    ctx.strokeStyle = color
    ctx.lineWidth = smooth ? 2.3 : 1.6
    ctx.stroke()
    ctx.lineTo(x(last.time), bottom)
    ctx.lineTo(x(first.time), bottom)
    ctx.closePath()
    ctx.fillStyle = fill
    ctx.fill()
    dot(ctx, x(last.time), y(last.value), color)
  }
  if (selected) {
    const cx = x(selected.time)
    const cy = y(selected.raw)
    ctx.strokeStyle = color
    ctx.lineWidth = 1
    ctx.setLineDash([3, 4])
    ctx.beginPath()
    ctx.moveTo(cx, top)
    ctx.lineTo(cx, bottom)
    ctx.stroke()
    ctx.setLineDash([])
    dot(ctx, cx, cy, color)
  }
  ctx.restore()
  return selected ? timeLabel(selected.time, true) + ' · ' + selected.raw.toFixed(1) + ' ' + unit : null
}

module.exports = { drawTrend, prepareTrend, timeLabel }
