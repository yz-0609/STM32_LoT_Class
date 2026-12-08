<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'

const props = defineProps({
  title: { type: String, required: true },
  subtitle: { type: String, default: '' },
  unit: { type: String, default: '' },
  color: { type: String, default: '#8eb8cd' },
  rawColor: { type: String, default: '' },
  data: { type: Array, default: () => [] },
  thresholds: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  rangeLabel: { type: String, default: '' },
})

const chartEl = ref(null)
const focusMode = ref(true)
let chart = null
let observer = null

const stats = computed(() => {
  const vals = props.data.map((p) => Number(p?.value)).filter((v) => Number.isFinite(v))
  if (!vals.length) return null
  let min = Infinity
  let max = -Infinity
  let sum = 0
  for (const v of vals) {
    if (v < min) min = v
    if (v > max) max = v
    sum += v
  }
  return {
    min: min.toFixed(1),
    avg: (sum / vals.length).toFixed(1),
    max: max.toFixed(1),
  }
})

function rgba(hex, alpha) {
  const value = hex.replace('#', '')
  const r = parseInt(value.slice(0, 2), 16)
  const g = parseInt(value.slice(2, 4), 16)
  const b = parseInt(value.slice(4, 6), 16)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function pad(value) {
  return String(value).padStart(2, '0')
}

function formatTooltipTime(timestamp) {
  const date = new Date(timestamp)
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

/* 局部二次加权回归滤波（时间感知 LOESS，三次方权核）：
   相比移动平均/EMA 不会压扁波峰抬高波谷，既极度顺滑又紧贴真实拐点，跨长断更自动分段 */
function solveWeightedQuadratic(xs, ys, ws) {
  let s0 = 0
  let s1 = 0
  let s2 = 0
  let s3 = 0
  let s4 = 0
  let t0 = 0
  let t1 = 0
  let t2 = 0
  for (let i = 0; i < xs.length; i++) {
    const w = ws[i]
    const x = xs[i]
    const y = ys[i]
    const x2 = x * x
    s0 += w
    s1 += w * x
    s2 += w * x2
    s3 += w * x2 * x
    s4 += w * x2 * x2
    t0 += w * y
    t1 += w * x * y
    t2 += w * x2 * y
  }
  if (s0 <= 1e-12) return null

  const det =
    s0 * (s2 * s4 - s3 * s3) -
    s1 * (s1 * s4 - s2 * s3) +
    s2 * (s1 * s3 - s2 * s2)

  // 点数太少或局部共线时退化为局部加权均值
  if (Math.abs(det) < 1e-9 || xs.length < 4) {
    return t0 / s0
  }

  // 在目标点 x = 0 处的拟合值就是常数项 a0
  const det0 =
    t0 * (s2 * s4 - s3 * s3) -
    s1 * (t1 * s4 - s3 * t2) +
    s2 * (t1 * s3 - s2 * t2)
  return det0 / det
}

function smoothSegmentLoess(seg, halfWindowMs = 85000) {
  const n = seg.length
  if (n <= 2) return seg.map(([t, v]) => [t, v])

  const out = new Array(n)
  let left = 0
  let right = 0

  for (let i = 0; i < n; i++) {
    const ti = seg[i][0]
    while (left < i && ti - seg[left][0] > halfWindowMs) left++
    while (right + 1 < n && seg[right + 1][0] - ti <= halfWindowMs) right++

    // 端点附近适度扩展窗宽以保持至少 7 个邻点，防止边缘抖动
    let lo = left
    let hi = right
    while (hi - lo + 1 < Math.min(n, 7)) {
      const canLeft = lo > 0
      const canRight = hi < n - 1
      if (!canLeft && !canRight) break
      if (!canLeft) hi++
      else if (!canRight) lo--
      else if (ti - seg[lo - 1][0] <= seg[hi + 1][0] - ti) lo--
      else hi++
    }

    const maxDist = Math.max(halfWindowMs, ti - seg[lo][0], seg[hi][0] - ti, 1)
    const xs = []
    const ys = []
    const ws = []
    let localMin = Infinity
    let localMax = -Infinity

    for (let j = lo; j <= hi; j++) {
      const dt = (seg[j][0] - ti) / maxDist
      const u = Math.min(1, Math.abs(dt))
      const t3 = 1 - u * u * u
      const w = t3 * t3 * t3 + 1e-4
      const v = seg[j][1]
      xs.push(dt)
      ys.push(v)
      ws.push(w)
      if (v < localMin) localMin = v
      if (v > localMax) localMax = v
    }

    const fit = solveWeightedQuadratic(xs, ys, ws)
    const span = Math.max(0.2, localMax - localMin)
    const clamped =
      fit === null || !Number.isFinite(fit)
        ? seg[i][1]
        : Math.max(localMin - span * 0.12, Math.min(localMax + span * 0.12, fit))
    out[i] = [ti, Number(clamped.toFixed(2))]
  }

  return out
}

function smoothSeriesZeroPhase(points, halfWindowMs = 85000, gapBreakMs = 120000) {
  if (points.length <= 2) return points.map(([t, v]) => [t, v])

  // 遇到超过 2 分钟的断更自动分段，不跨空白桥接
  const segments = []
  let current = [points[0]]
  for (let i = 1; i < points.length; i++) {
    if (points[i][0] - points[i - 1][0] > gapBreakMs) {
      segments.push(current)
      current = [points[i]]
    } else {
      current.push(points[i])
    }
  }
  segments.push(current)

  return segments.flatMap((seg) => smoothSegmentLoess(seg, halfWindowMs))
}

function buildOption() {
  const points = props.data
    .filter((point) => Number.isFinite(point.time) && Number.isFinite(point.value))
    .map((point) => [point.time, point.value])
  const filteredPoints = smoothSeriesZeroPhase(points)
  const rawStrokeColor = props.rawColor || props.color

  const dataValues = points.map((p) => p[1])
  const validThresholds = props.thresholds
    .map((entry) => ({ ...entry, num: Number(entry.value) }))
    .filter((entry) => Number.isFinite(entry.num))

  let min
  let max
  if (dataValues.length) {
    const dataMin = Math.min(...dataValues)
    const dataMax = Math.max(...dataValues)
    const dataSpan = Math.max(0.8, dataMax - dataMin)

    if (focusMode.value) {
      const nearby = validThresholds
        .map((t) => t.num)
        .filter((v) => v >= dataMin - Math.max(6, dataSpan * 2.2) && v <= dataMax + Math.max(6, dataSpan * 2.2))
      const combined = [...dataValues, ...nearby]
      const rawMin = Math.min(...combined)
      const rawMax = Math.max(...combined)
      const padding = Math.max(0.6, (rawMax - rawMin) * 0.22)
      min = Number((rawMin - padding).toFixed(1))
      max = Number((rawMax + padding).toFixed(1))
    } else {
      const combined = [...dataValues, ...validThresholds.map((t) => t.num)]
      const rawMin = Math.min(...combined)
      const rawMax = Math.max(...combined)
      const padding = Math.max(0.8, (rawMax - rawMin) * 0.14)
      min = Number((rawMin - padding).toFixed(1))
      max = Number((rawMax + padding).toFixed(1))
    }
  } else if (validThresholds.length) {
    const rawMin = Math.min(...validThresholds.map((t) => t.num))
    const rawMax = Math.max(...validThresholds.map((t) => t.num))
    const padding = Math.max(1, (rawMax - rawMin) * 0.16)
    min = Number((rawMin - padding).toFixed(1))
    max = Number((rawMax + padding).toFixed(1))
  }

  const visibleThresholds = validThresholds.filter(
    (entry) => min === undefined || max === undefined || (entry.num >= min && entry.num <= max),
  )

  const markLineData = visibleThresholds.map((entry) => ({
    yAxis: entry.num,
    name: entry.label,
    lineStyle: {
      color: entry.color || '#9a8c74',
      type: [3, 4],
      width: 1,
      opacity: 0.55,
    },
    label: {
      show: true,
      position: 'insideEndTop',
      formatter: `${entry.label} ${entry.num.toFixed(1)}${props.unit}`,
      color: '#9aa0ad',
      fontSize: 10,
      fontFamily: 'SF Mono, Consolas, monospace',
      backgroundColor: '#121419',
      borderColor: 'rgba(255, 255, 255, 0.1)',
      borderWidth: 1,
      borderRadius: 4,
      padding: [2, 6],
    },
  }))

  const markAreaData = []
  if (min !== undefined && max !== undefined) {
    for (const entry of visibleThresholds) {
      if (entry.label === '上限' && entry.num < max) {
        markAreaData.push([
          { yAxis: entry.num, itemStyle: { color: 'rgba(198, 107, 107, 0.045)' } },
          { yAxis: max },
        ])
      }
      if (entry.label === '下限' && entry.num > min) {
        markAreaData.push([
          { yAxis: min, itemStyle: { color: 'rgba(121, 163, 184, 0.04)' } },
          { yAxis: entry.num },
        ])
      }
    }
  }

  const latestPoint = filteredPoints.length ? [filteredPoints[filteredPoints.length - 1]] : []
  const reduceMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  return {
    animation: !reduceMotion,
    animationDuration: reduceMotion ? 0 : 320,
    animationEasing: 'cubicOut',
    animationDurationUpdate: reduceMotion ? 0 : 200,
    grid: { left: 46, right: 16, top: 28, bottom: 26 },
    tooltip: {
      trigger: 'axis',
      backgroundColor: '#161920',
      borderColor: 'rgba(255, 255, 255, 0.12)',
      borderWidth: 1,
      borderRadius: 8,
      padding: [9, 12],
      textStyle: { color: '#eceef2', fontSize: 12 },
      axisPointer: {
        type: 'line',
        lineStyle: { color: 'rgba(255, 255, 255, 0.18)', width: 1 },
      },
      formatter(params) {
        const list = Array.isArray(params) ? params : [params]
        const filtered = list.find((item) => item?.seriesName === '滤波趋势')
        const raw = list.find((item) => item?.seriesName === '原始读数')
        const anchor = filtered || raw || list[0]
        if (!anchor || !Array.isArray(anchor.value)) return ''
        const rows = []
        if (filtered && Array.isArray(filtered.value)) {
          rows.push(`<div style="margin-top:5px;display:flex;align-items:baseline;justify-content:space-between;gap:14px">
            <span style="display:inline-flex;align-items:center;gap:6px;color:#b4bac6;font-size:11px">
              <span style="width:10px;height:2px;background:${props.color};display:inline-block"></span>滤波
            </span>
            <span style="font-family:SF Pro Display,Segoe UI,sans-serif">
              <strong style="font-size:16px;font-weight:500;color:#f3f5f8">${Number(filtered.value[1]).toFixed(1)}</strong>
              <span style="color:#9096a3;font-size:11px;margin-left:3px">${props.unit}</span>
            </span>
          </div>`)
        }
        if (raw && Array.isArray(raw.value)) {
          rows.push(`<div style="margin-top:3px;display:flex;align-items:baseline;justify-content:space-between;gap:14px">
            <span style="display:inline-flex;align-items:center;gap:6px;color:#7a808f;font-size:11px">
              <span style="width:10px;height:1px;background:${rgba(rawStrokeColor, 0.5)};display:inline-block"></span>原始
            </span>
            <span style="font-family:SF Mono,Consolas,monospace;font-size:12px;color:#8e95a3">
              ${Number(raw.value[1]).toFixed(1)} ${props.unit}
            </span>
          </div>`)
        }
        return `<div style="color:#7d8391;font-size:10px;font-family:SF Mono,Consolas,monospace">${formatTooltipTime(anchor.value[0])}</div>${rows.join('')}`
      },
    },
    xAxis: {
      type: 'time',
      boundaryGap: false,
      axisLine: { lineStyle: { color: 'rgba(255, 255, 255, 0.08)' } },
      axisTick: { show: false },
      axisLabel: {
        color: '#636978',
        fontSize: 10,
        fontFamily: 'SF Mono, Consolas, monospace',
        hideOverlap: true,
        formatter: (value) => {
          const date = new Date(value)
          return `${pad(date.getHours())}:${pad(date.getMinutes())}`
        },
      },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      min,
      max,
      scale: true,
      splitNumber: 4,
      name: props.unit,
      nameGap: 10,
      nameTextStyle: {
        color: '#636978',
        fontSize: 10,
        fontFamily: 'SF Mono, Consolas, monospace',
        align: 'right',
        padding: [0, 4, 0, 0],
      },
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        color: '#636978',
        fontSize: 10,
        fontFamily: 'SF Mono, Consolas, monospace',
        formatter: (value) => Number(value).toFixed(1),
      },
      splitLine: {
        lineStyle: { color: 'rgba(255, 255, 255, 0.048)', type: 'solid' },
      },
    },
    series: [
      {
        name: '原始读数',
        type: 'line',
        data: points,
        showSymbol: false,
        smooth: false,
        silent: false,
        lineStyle: {
          width: 1.1,
          color: rgba(rawStrokeColor, 0.28),
        },
        itemStyle: {
          color: rgba(rawStrokeColor, 0.45),
        },
        emphasis: {
          disabled: true,
        },
        z: 2,
      },
      {
        name: '滤波趋势',
        type: 'line',
        data: filteredPoints,
        showSymbol: false,
        symbol: 'circle',
        symbolSize: 5,
        smooth: 0.42,
        lineStyle: {
          width: 2.3,
          cap: 'round',
          color: props.color,
          shadowColor: rgba(props.color, 0.26),
          shadowBlur: 6,
        },
        itemStyle: {
          color: '#f3f5f8',
          borderColor: props.color,
          borderWidth: 1.8,
        },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: rgba(props.color, 0.13) },
            { offset: 0.78, color: rgba(props.color, 0.02) },
            { offset: 1, color: rgba(props.color, 0) },
          ]),
        },
        markLine: {
          silent: true,
          symbol: 'none',
          animation: false,
          data: markLineData,
        },
        markArea: {
          silent: true,
          animation: false,
          data: markAreaData,
        },
        z: 4,
      },
      {
        name: '最新采样',
        type: 'scatter',
        coordinateSystem: 'cartesian2d',
        data: latestPoint,
        symbolSize: 6.5,
        itemStyle: {
          color: '#f5f6f8',
          borderColor: props.color,
          borderWidth: 2,
        },
        tooltip: { show: false },
        z: 6,
      },
    ],
  }
}

function render() {
  if (!chart) return
  chart.setOption(buildOption(), true)
}

function toggleFocusMode() {
  focusMode.value = !focusMode.value
  render()
}

async function init() {
  await nextTick()
  if (!chartEl.value) return
  chart = echarts.init(chartEl.value, null, { renderer: 'canvas' })
  chart.setOption(buildOption(), true)
  observer = new ResizeObserver(() => chart && chart.resize())
  observer.observe(chartEl.value)
}

onMounted(init)
onBeforeUnmount(() => {
  if (observer) observer.disconnect()
  if (chart) chart.dispose()
})

watch([() => props.data, () => props.thresholds, () => props.color], render, { deep: true })
</script>

<template>
  <div class="chart-wrap">
    <div class="chart-heading">
      <div class="chart-title-line">
        <span class="chart-swatch" :style="{ background: color }" aria-hidden="true"></span>
        <h3>{{ title }}</h3>
        <span v-if="rangeLabel" class="chart-range">{{ rangeLabel }}</span>
        <span class="chart-legend" aria-hidden="true">
          <span><i class="lg-filtered" :style="{ background: color }"></i>滤波</span>
          <span><i class="lg-raw" :style="{ background: rawColor || color }"></i>原始</span>
        </span>
      </div>

      <div class="chart-controls">
        <div v-if="stats" class="chart-stats" aria-label="区间统计">
          <span><em>低</em> {{ stats.min }}</span>
          <span><em>均</em> {{ stats.avg }}</span>
          <span><em>高</em> {{ stats.max }}</span>
        </div>
        <button
          type="button"
          class="scale-toggle"
          :class="{ active: !focusMode }"
          :aria-pressed="!focusMode"
          :title="focusMode ? '当前聚焦曲线波动，点击显示全部阈值范围' : '当前显示全部阈值范围，点击聚焦波动'"
          @click="toggleFocusMode"
        >
          {{ focusMode ? '聚焦波动' : '含全部阈值' }}
        </button>
        <span class="chart-points">{{ data.length }} pts</span>
      </div>
    </div>

    <div class="chart-stage">
      <div
        ref="chartEl"
        class="chart-canvas"
        role="img"
        :aria-label="`${title}历史曲线，共 ${data.length} 个数据点`"
      ></div>

      <div v-if="loading" class="chart-empty">
        <span class="chart-spinner" aria-hidden="true"></span>
        正在读取历史数据…
      </div>
      <div v-else-if="!data.length" class="chart-empty">暂无历史数据</div>
    </div>
  </div>
</template>

<style scoped>
.chart-wrap {
  position: relative;
}

.chart-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 10px;
}

.chart-title-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chart-swatch {
  width: 8px;
  height: 2px;
  border-radius: 1px;
}

.chart-heading h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: var(--text-primary);
}

.chart-range {
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.06em;
  color: var(--text-muted);
}

.chart-legend {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  margin-left: 6px;
  padding-left: 10px;
  border-left: 1px solid var(--border-subtle);
  font-size: 10px;
  color: var(--text-muted);
}

.chart-legend > span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.lg-filtered {
  width: 11px;
  height: 2px;
  border-radius: 1px;
}

.lg-raw {
  width: 11px;
  height: 1px;
  opacity: 0.4;
}

.chart-controls {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.chart-stats {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.chart-stats em {
  font-style: normal;
  color: var(--text-muted);
  margin-right: 3px;
  font-family: var(--font-sans);
  font-size: 10px;
}

.scale-toggle {
  height: 24px;
  padding: 0 9px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: transparent;
  color: var(--text-secondary);
  font-size: 11px;
  cursor: pointer;
  transition: border-color 0.2s ease, color 0.2s ease, background 0.2s ease;
}

.scale-toggle:hover {
  border-color: var(--border-default);
  color: var(--text-primary);
  background: var(--bg-hover);
}

.scale-toggle.active {
  border-color: var(--border-strong);
  color: var(--text-primary);
  background: var(--bg-active);
}

.chart-points {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
}

.chart-stage {
  position: relative;
}

.chart-canvas {
  width: 100%;
  height: 256px;
}

.chart-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border-radius: var(--radius-md);
  font-size: 12px;
  color: var(--text-secondary);
  background: rgba(18, 20, 25, 0.78);
}

.chart-spinner {
  width: 13px;
  height: 13px;
  border: 1.5px solid rgba(255, 255, 255, 0.14);
  border-top-color: var(--text-secondary);
  border-radius: 50%;
  animation: chart-spin 0.85s linear infinite;
}

@keyframes chart-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 640px) {
  .chart-canvas {
    height: 196px;
  }

  .chart-range,
  .chart-points,
  .chart-legend {
    display: none;
  }

  .chart-stats {
    gap: 8px;
    font-size: 10px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chart-spinner {
    animation: none;
  }
}
</style>
