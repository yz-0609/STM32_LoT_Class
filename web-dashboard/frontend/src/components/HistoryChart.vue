<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'

const props = defineProps({
  title: { type: String, required: true },
  unit: { type: String, default: '' },
  color: { type: String, default: '#116248' },
  data: { type: Array, default: () => [] },
  thresholds: { type: Array, default: () => [] },
  smooth: Boolean,
  end: Number,
  minutes: Number,
  loading: { type: Boolean, default: false },
})

const chartEl = ref(null)
let chart = null
let observer = null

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

const samples = computed(() => props.data.filter(p =>
  Number.isFinite(p.value) && p.time >= props.end - props.minutes * 60000 && p.time <= props.end
))
const stats = computed(() => {
  const values = samples.value.map(p => p.value)
  if (!values.length) return ''
  const average = values.reduce((a, b) => a + b, 0) / values.length
  return '最低 ' + Math.min(...values).toFixed(1) + '　平均 ' + average.toFixed(1) + '　最高 ' + Math.max(...values).toFixed(1)
})

// Only the rendered line is smoothed. Store the measurement in the third dimension.
function lineData(rows) {
  const points = []
  let first = 0
  while (first < rows.length) {
    let last = first
    while (last + 1 < rows.length && rows[last + 1].time - rows[last].time <= 30000) last++
    if (first) points.push([(rows[first - 1].time + rows[first].time) / 2, null, null])
    for (let i = first; i <= last; i++) {
      const radius = props.smooth ? Math.min(3, i - first, last - i) : 0
      let sum = 0
      for (let offset = -radius; offset <= radius; offset++) {
        sum += rows[i + offset].value * (radius + 1 - Math.abs(offset))
      }
      points.push([rows[i].time, sum / ((radius + 1) ** 2), rows[i].value])
    }
    first = last + 1
  }
  return points
}

function buildOption() {
  const points = lineData(samples.value)
  const thresholdValues = props.thresholds
    .map((entry) => Number(entry.value))
    .filter((value) => Number.isFinite(value))
  const values = [...samples.value.map(p => p.value), ...thresholdValues]
  let min
  let max
  let interval
  if (values.length) {
    const rawMin = Math.min(...values)
    const rawMax = Math.max(...values)
    const span = Math.max(1.5, (rawMax - rawMin) * 1.2)
    interval = [0.5, 1, 2, 2.5, 5, 10, 20, 25, 50].find(n => span <= n * 5) || 100
    const pad = Math.max(interval * 0.35, (rawMax - rawMin) * 0.08)
    min = Math.floor((rawMin - pad) / interval) * interval
    max = Math.ceil((rawMax + pad) / interval) * interval
    while (max - min < interval * 4) {
      if (rawMin - min < max - rawMax) min -= interval
      else max += interval
    }
  }

  const markLineData = props.thresholds
    .filter((entry) => Number.isFinite(Number(entry.value)))
    .map((entry) => ({
      yAxis: Number(entry.value),
      name: entry.label,
      lineStyle: { color: entry.color || '#ffc15c', type: 'dashed', width: 1, opacity: 0.75 },
      label: {
        show: true,
        position: 'insideEndTop',
        formatter: `${entry.label} ${Number(entry.value).toFixed(1)}${props.unit}`,
        color: entry.color || '#ffc15c',
        fontSize: 11,
        backgroundColor: '#fffdf9',
        padding: [2, 4],
      },
    }))

  return {
    animation: false,
    grid: { left: 50, right: 24, top: 14, bottom: 34 },
    tooltip: {
      trigger: 'axis', confine: true,
      backgroundColor: '#fffdf9',
      borderColor: rgba(props.color, 0.42),
      borderWidth: 1,
      padding: [9, 12],
      textStyle: { color: '#625f56', fontSize: 11 },
      axisPointer: { type: 'line', lineStyle: { color: rgba(props.color, 0.45), width: 1 } },
      formatter(params) {
        const first = Array.isArray(params) ? params[0] : params
        if (!first || first.value[2] == null) return ''
        return `<div style="color:#625f56;font-size:12px;letter-spacing:.05em">${formatTooltipTime(first.value[0])}</div>
          <div style="margin-top:5px;display:flex;align-items:baseline;gap:6px">
            <span style="width:6px;height:6px;border-radius:50%;background:${props.color};display:inline-block"></span>实测
            <strong style="font-size:18px;color:#625f56;font-family:inherit">${Number(first.value[2]).toFixed(1)}</strong>
            <span style="color:${props.color};font-size:11px">${props.unit}</span>
          </div>`
      },
    },
    xAxis: {
      type: 'time', splitNumber: 6, minInterval: props.minutes * 60000 / 8,
      min: props.end - props.minutes * 60000,
      max: props.end,
      boundaryGap: false,
      axisLine: { lineStyle: { color: '#cac6bc' } },
      axisTick: { show: false },
      axisLabel: {
        color: '#625f56',
        fontSize: 11,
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
      interval,
      scale: true,
      name: "",
      nameTextStyle: { color: '#625f56', fontSize: 11, padding: [0, 0, 4, 0] },
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        color: '#625f56',
        fontSize: 11,
        formatter: (value) => Number(value).toFixed(1),
      },
      splitLine: { lineStyle: { color: '#dedbd2', type: 'dashed' } },
    },
    series: [
      {
        name: props.title,
        type: 'line',
        data: points,
        encode: { x: 0, y: 1 },
        showSymbol: true,
        symbol: 'circle',
        symbolSize: (v, params) => {
          const i = params.dataIndex
          return v[1] != null && points[i - 1]?.[1] == null && points[i + 1]?.[1] == null ? 7 : 0
        },
        markPoint: {
          symbol: 'circle', symbolSize: 9, label: { show: false },
          itemStyle: { color: props.color, borderColor: '#fff', borderWidth: 1.5 },
          data: points.length ? [{ coord: points[points.length - 1].slice(0, 2) }] : [],
        },
        smooth: props.smooth ? 0.35 : false,
        smoothMonotone: 'x',
        lineStyle: { color: props.color, width: props.smooth ? 2.4 : 1.6, join: 'round' },
        itemStyle: { color: props.color },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: rgba(props.color, 0.3) },
            { offset: 0.62, color: rgba(props.color, 0.07) },
            { offset: 1, color: rgba(props.color, 0) },
          ]),
        },
        markLine: {
          silent: true,
          symbol: 'none',
          animation: false,
          data: markLineData,
        },
      },
    ],
  }
}

function render() {
  if (!chart) return
  chart.setOption(buildOption(), true)
}

async function init() {
  await nextTick()
  if (!chartEl.value) return
  chart = echarts.init(chartEl.value, null, { renderer: 'canvas' })
  chart.group = 'climate'
  echarts.connect('climate')
  chart.setOption(buildOption(), true)
  observer = new ResizeObserver(() => {
    if (!chart) return
    chart.dispatchAction({ type: 'hideTip' })
    chart.resize()
  })
  observer.observe(chartEl.value)
}

onMounted(init)
onBeforeUnmount(() => {
  if (observer) observer.disconnect()
  if (chart) chart.dispose()
})

watch([samples, () => props.thresholds, () => props.smooth], render)
</script>

<template>
  <div class="chart-wrap">
    <h3><img :src="unit === '°C' ? '/art/temp.svg' : '/art/water.svg'" alt="">{{ title }} {{ unit }}
      <small>{{ samples.length }} 个采样点</small>
    </h3>
    <div class="chart-stats" v-if="stats">{{ stats }}</div>
    <div ref="chartEl" class="chart-canvas" role="img" :aria-label="title"></div>
    <div v-if="loading || !samples.length" class="chart-empty">{{ loading ? '正在读取历史数据…' : '暂无历史数据' }}</div>
  </div>
</template>
