<script setup>
import { computed } from 'vue'

const props = defineProps({
  title: { type: String, required: true },
  code: { type: String, default: '' },
  value: { type: Number, default: null },
  unit: { type: String, default: '' },
  time: { type: Number, default: null },
  stale: { type: Boolean, default: false },
  hint: { type: String, default: '' },
  accent: { type: String, default: 'temp' },
  historyCount: { type: Number, default: 0 },
  minThreshold: { type: Number, default: null },
  maxThreshold: { type: Number, default: null },
  scaleMin: { type: Number, default: 0 },
  scaleMax: { type: Number, default: 100 },
  delta: { type: Number, default: null },
})

const available = computed(() => typeof props.value === 'number' && Number.isFinite(props.value))
const display = computed(() => (available.value ? props.value.toFixed(1) : '—'))

function clamp01(ratio) {
  return Math.max(0, Math.min(1, ratio))
}

function toRatio(val) {
  if (typeof val !== 'number' || !Number.isFinite(val)) return null
  const span = props.scaleMax - props.scaleMin
  if (span <= 0) return 0
  return clamp01((val - props.scaleMin) / span)
}

const valueRatio = computed(() => (available.value ? toRatio(props.value) : 0))
const minRatio = computed(() => toRatio(props.minThreshold))
const maxRatio = computed(() => toRatio(props.maxThreshold))

const alertState = computed(() => {
  if (!available.value) return 'empty'
  if (props.stale) return 'stale'
  if (props.maxThreshold !== null && props.value > props.maxThreshold) return 'high'
  if (props.minThreshold !== null && props.value < props.minThreshold) return 'low'
  if (props.minThreshold === null || props.maxThreshold === null) return 'unknown'
  return 'normal'
})

const statusMeta = computed(() => {
  switch (alertState.value) {
    case 'high':
      return { label: '高于上限', tone: 'alert' }
    case 'low':
      return { label: '低于下限', tone: 'alert' }
    case 'stale':
      return { label: '数据陈旧', tone: 'warn' }
    case 'unknown':
      return { label: '待定区间', tone: 'idle' }
    case 'empty':
      return { label: '等待上报', tone: 'idle' }
    default:
      return { label: '正常', tone: 'ok' }
  }
})

const deltaInfo = computed(() => {
  if (typeof props.delta !== 'number' || !Number.isFinite(props.delta)) return null
  const rounded = Number(props.delta.toFixed(1))
  if (Math.abs(rounded) < 0.1) return { text: '0.0', dir: 'flat' }
  return {
    text: `${rounded > 0 ? '+' : ''}${rounded.toFixed(1)} ${props.unit}`,
    dir: rounded > 0 ? 'up' : 'down',
  }
})

const timeText = computed(() => {
  if (!props.time) return '等待上报'
  const date = new Date(props.time)
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  const ss = String(date.getSeconds()).padStart(2, '0')
  return `${props.stale ? '陈旧' : '更新'} ${hh}:${mm}:${ss}`
})

/* 极简精密 240° 仪表弧（哑光细线、无模糊滤镜） */
const CX = 48
const CY = 48
const RADIUS = 37
const START_DEG = 150
const SWEEP_DEG = 240
const ARC_LENGTH = 100

function polar(deg, r = RADIUS) {
  const rad = (deg * Math.PI) / 180
  return {
    x: CX + r * Math.cos(rad),
    y: CY + r * Math.sin(rad),
  }
}

function describeArc(startRatio, endRatio, r = RADIUS) {
  const s = clamp01(startRatio)
  const e = clamp01(endRatio)
  if (e <= s + 0.001) return ''
  const startAngle = START_DEG + s * SWEEP_DEG
  const endAngle = START_DEG + e * SWEEP_DEG
  const p1 = polar(startAngle, r)
  const p2 = polar(endAngle, r)
  const largeArc = endAngle - startAngle > 180 ? 1 : 0
  return `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`
}

const trackPath = describeArc(0, 1)
const safeBandPath = computed(() => {
  if (minRatio.value === null || maxRatio.value === null) return ''
  if (maxRatio.value <= minRatio.value) return ''
  return describeArc(minRatio.value, maxRatio.value, RADIUS)
})
const activeDashOffset = computed(() => ARC_LENGTH * (1 - (available.value ? valueRatio.value : 0)))
const tipPoint = computed(() => polar(START_DEG + valueRatio.value * SWEEP_DEG, RADIUS))

const ticks = Array.from({ length: 17 }, (_, i) => {
  const ratio = i / 16
  const deg = START_DEG + ratio * SWEEP_DEG
  const major = i % 4 === 0
  const outer = polar(deg, 45)
  const inner = polar(deg, major ? 41.5 : 43)
  return { x1: outer.x, y1: outer.y, x2: inner.x, y2: inner.y, major }
})

/* 底部卡尺刻度条：取整后再夹紧，严格保证 left + width <= 100% */
const railSafeStyle = computed(() => {
  if (minRatio.value === null || maxRatio.value === null || maxRatio.value < minRatio.value) {
    return { left: '0%', width: '0%' }
  }
  const start = Math.round(minRatio.value * 10000) / 100
  const end = Math.round(maxRatio.value * 10000) / 100
  const width = Math.max(0, Math.min(100 - start, Math.round((end - start) * 100) / 100))
  return {
    left: `${start.toFixed(2)}%`,
    width: `${width.toFixed(2)}%`,
  }
})

const railPinStyle = computed(() => ({
  left: `${(valueRatio.value * 100).toFixed(2)}%`,
}))
</script>

<template>
  <article
    class="metric-card"
    :class="[
      accent,
      {
        'is-stale': stale,
        'is-empty': !available,
        'is-alert': alertState === 'high' || alertState === 'low',
      },
    ]"
  >
    <div class="metric-head">
      <div class="metric-title-wrap">
        <span class="metric-label">{{ title }}</span>
        <span class="metric-code">{{ code }}</span>
      </div>
      <span class="metric-status" :class="`tone-${statusMeta.tone}`">
        <i aria-hidden="true"></i>{{ statusMeta.label }}
      </span>
    </div>

    <div class="metric-main">
      <div class="metric-readout">
        <div class="metric-number metric-value" :aria-label="`${title} ${display} ${unit}`">
          <span>{{ display }}</span>
          <span v-if="available" class="metric-unit">{{ unit }}</span>
        </div>

        <div class="metric-meta-line">
          <span v-if="deltaInfo" class="delta-text" :class="`dir-${deltaInfo.dir}`">
            近期 {{ deltaInfo.text }}
          </span>
          <span class="metric-hint">{{ hint }}</span>
        </div>
      </div>

      <div class="metric-dial" aria-hidden="true">
        <svg viewBox="0 0 96 96" fill="none">
          <g class="dial-ticks">
            <line
              v-for="(tick, idx) in ticks"
              :key="idx"
              :x1="tick.x1"
              :y1="tick.y1"
              :x2="tick.x2"
              :y2="tick.y2"
              :class="{ major: tick.major }"
            />
          </g>

          <path :d="trackPath" class="dial-track" stroke-linecap="round" />
          <path v-if="safeBandPath" :d="safeBandPath" class="dial-safe" stroke-linecap="round" />
          <path
            :d="trackPath"
            pathLength="100"
            class="dial-progress"
            stroke-dasharray="100 100"
            :stroke-dashoffset="activeDashOffset"
            stroke-linecap="round"
          />

          <circle v-if="available" :cx="tipPoint.x" :cy="tipPoint.y" r="2.6" class="dial-tip-core" />
        </svg>

        <div class="dial-center">
          <span class="dial-pct">{{ available ? `${Math.round(valueRatio * 100)}%` : '—' }}</span>
          <span class="dial-scale">{{ scaleMin }}–{{ scaleMax }}</span>
        </div>
      </div>
    </div>

    <div class="metric-rail-block">
      <div class="metric-rail" aria-hidden="true">
        <span class="rail-safe" :style="railSafeStyle"></span>
        <span v-if="available" class="rail-pin" :style="railPinStyle"></span>
      </div>
      <div class="metric-foot">
        <span class="metric-time" :class="{ warn: stale }">{{ timeText }}</span>
        <span class="metric-count" v-if="historyCount">{{ historyCount }} pts</span>
      </div>
    </div>
  </article>
</template>

<style scoped>
.metric-card {
  --accent: var(--accent-temp);
  --accent-rgb: var(--accent-temp-rgb);
  position: relative;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 192px;
  padding: 18px 20px 16px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-subtle);
  background: var(--glass-surface);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  box-shadow: var(--glass-shadow);
  transition: border-color 0.24s ease, background 0.24s ease;
}

/* 仅左上角柔和斜向玻璃微反光，去掉四周生硬白圈 */
.metric-card::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: var(--glass-sheen);
  pointer-events: none;
  z-index: 0;
}

.metric-card > * {
  position: relative;
  z-index: 1;
}

.metric-card:hover {
  border-color: var(--border-default);
  background: var(--glass-surface-hover);
}

.metric-card.humidity {
  --accent: var(--accent-humid);
  --accent-rgb: var(--accent-humid-rgb);
}

.metric-card.is-alert {
  --accent: var(--accent-danger);
  --accent-rgb: 198, 107, 107;
  border-color: rgba(198, 107, 107, 0.35);
}

.metric-card.is-stale {
  border-color: rgba(191, 164, 117, 0.32);
}

.metric-card.is-empty {
  --accent: #6c7382;
  --accent-rgb: 108, 115, 130;
}

.metric-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.metric-title-wrap {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.metric-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}

.metric-code {
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.08em;
  color: var(--text-muted);
}

.metric-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.metric-status i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--text-muted);
}

.metric-status.tone-ok {
  color: var(--text-secondary);
}

.metric-status.tone-ok i {
  background: var(--accent-ok);
}

.metric-status.tone-warn {
  color: var(--accent-warn);
}

.metric-status.tone-warn i {
  background: var(--accent-warn);
}

.metric-status.tone-alert {
  color: var(--accent-danger);
}

.metric-status.tone-alert i {
  background: var(--accent-danger);
}

.metric-main {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-top: 10px;
}

.metric-readout {
  min-width: 0;
  flex: 1 1 auto;
}

.metric-number {
  display: flex;
  align-items: baseline;
  gap: 6px;
  font-family: var(--font-display);
  font-size: clamp(40px, 3.4vw, 52px);
  font-weight: 500;
  line-height: 1;
  letter-spacing: -0.035em;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.is-empty .metric-number {
  color: var(--text-muted);
}

.metric-unit {
  font-size: 15px;
  font-weight: 400;
  letter-spacing: 0;
  color: var(--text-secondary);
}

.metric-meta-line {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin-top: 10px;
}

.delta-text {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-secondary);
  font-variant-numeric: tabular-nums;
}

.delta-text.dir-up {
  color: var(--accent-temp);
}

.delta-text.dir-down {
  color: var(--accent-humid);
}

.metric-hint {
  font-size: 11px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 克制精密仪盘：无模糊发光，纯实线刻度 */
.metric-dial {
  position: relative;
  width: 92px;
  height: 92px;
  flex: 0 0 auto;
}

.metric-dial > svg {
  width: 100%;
  height: 100%;
  overflow: visible;
}

.dial-ticks line {
  stroke: rgba(255, 255, 255, 0.12);
  stroke-width: 1;
}

.dial-ticks line.major {
  stroke: rgba(255, 255, 255, 0.28);
}

.dial-track {
  stroke: rgba(255, 255, 255, 0.065);
  stroke-width: 3.4;
}

.dial-safe {
  stroke: rgba(255, 255, 255, 0.16);
  stroke-width: 3.4;
}

.dial-progress {
  stroke: var(--accent);
  stroke-width: 3.6;
  transition: stroke-dashoffset 0.55s cubic-bezier(0.22, 1, 0.36, 1);
}

.dial-tip-core {
  fill: var(--text-primary);
}

.dial-center {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  padding-top: 4px;
}

.dial-pct {
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.dial-scale {
  font-family: var(--font-mono);
  font-size: 9px;
  color: var(--text-muted);
}

/* 底部游标卡尺轨道 */
.metric-rail-block {
  margin-top: 14px;
}

.metric-rail {
  position: relative;
  height: 3px;
  border-radius: 2px;
  background: rgba(255, 255, 255, 0.065);
}

.rail-safe {
  position: absolute;
  top: 0;
  bottom: 0;
  border-radius: 2px;
  background: rgba(var(--accent-rgb), 0.38);
  transition: left 0.3s ease, width 0.3s ease;
}

.rail-pin {
  position: absolute;
  top: 50%;
  width: 2px;
  height: 11px;
  border-radius: 1px;
  background: var(--text-primary);
  transform: translate(-50%, -50%);
  transition: left 0.5s cubic-bezier(0.22, 1, 0.36, 1);
}

.metric-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 9px;
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
}

.metric-time.warn {
  color: var(--accent-warn);
}

@media (max-width: 640px) {
  .metric-card {
    min-height: 176px;
    padding: 16px 16px 14px;
  }

  .metric-dial {
    width: 84px;
    height: 84px;
  }

  .metric-number {
    font-size: 38px;
  }
}
</style>
