<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { api, ApiError } from './api'
import HistoryChart from './components/HistoryChart.vue'
import MetricCard from './components/MetricCard.vue'
import ParticleBackdrop from './components/ParticleBackdrop.vue'

const LEDS = [
  { id: 'led_1', label: '红灯', code: 'led_1', pin: 'PF6', tone: 'red' },
  { id: 'led_2', label: '绿灯', code: 'led_2', pin: 'PF7', tone: 'green' },
  { id: 'led_3', label: '蓝灯', code: 'led_3', pin: 'PF8', tone: 'blue' },
]

const BUZZER_MODES = [
  { value: 0, label: '关闭', desc: '强制静音' },
  { value: 1, label: '强制开启', desc: '持续鸣响' },
  { value: 2, label: '自动报警', desc: '超限触发' },
]

const THRESHOLD_META = {
  temp_min: { label: '温度下限', min: 0, max: 50, unit: '°C' },
  temp_threshold: { label: '温度上限', min: 0, max: 50, unit: '°C' },
  humidity_min: { label: '湿度下限', min: 0, max: 100, unit: '%RH' },
  humidity_max: { label: '湿度上限', min: 0, max: 100, unit: '%RH' },
}
const THRESHOLD_FIELDS = Object.keys(THRESHOLD_META)

const health = ref(null)
const overview = ref(null)
const backendOnline = ref(false)
const backendChecked = ref(false)
const globalError = ref('')
const loading = ref(true)
const refreshing = ref(false)
const nowTick = ref(Date.now())
const lastOverviewAt = ref(0)
const toasts = ref([])
let toastSequence = 0
const toastTimers = new Map()
let pollTimer = null
let clockTimer = null
let waitTimer = null
let isUnmounted = false
let overviewEpoch = 0
let overviewRequestSeq = 0
let pendingOverviewRefresh = false

/* ------------------------------------------------------------ 基础格式化 */
function pad(value) {
  return String(value).padStart(2, '0')
}

function formatTime(timestamp) {
  if (!timestamp) return '—'
  const date = new Date(timestamp)
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

function formatFullTime(timestamp) {
  if (!timestamp) return '—'
  const date = new Date(timestamp)
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${formatTime(timestamp)}`
}

function toNumber(value) {
  if (value === null || value === undefined || value === '') return null
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

function notify(message, tone = 'info') {
  if (isUnmounted) return
  const id = ++toastSequence
  toasts.value.push({ id, message, tone })
  const timer = window.setTimeout(() => {
    toastTimers.delete(id)
    if (isUnmounted) return
    toasts.value = toasts.value.filter((toast) => toast.id !== id)
  }, 4600)
  toastTimers.set(id, timer)
}

/* ---------------------------------------------------------------- 头部状态 */
const isMock = computed(() => Boolean(overview.value?.mock ?? health.value?.mock))
const deviceName = computed(
  () => overview.value?.device_name || health.value?.device_name || 'stm32f407_01',
)
const productId = computed(
  () => overview.value?.product_id || health.value?.product_id || '86XzdyZ2xJ',
)
const staleAfter = computed(
  () => toNumber(overview.value?.device?.stale_after_seconds) ?? 30,
)
const lastReportTime = computed(
  () => toNumber(overview.value?.device?.last_report_time) ?? null,
)
const dataAge = computed(() => {
  if (!lastReportTime.value) return null
  return Math.max(0, (nowTick.value - lastReportTime.value) / 1000)
})
const dataStatus = computed(() => {
  if (!backendChecked.value) return { key: 'wait', label: '连接中' }
  if (!backendOnline.value) return { key: 'offline', label: '链路中断' }
  if (!overview.value) return { key: 'nodata', label: '等待数据' }
  if (overview.value.device?.status === 'no_data') return { key: 'nodata', label: '暂无数据' }
  if (
    overview.value.device?.status === 'stale' ||
    (dataAge.value !== null && dataAge.value > staleAfter.value)
  ) {
    return { key: 'stale', label: '数据陈旧' }
  }
  return { key: 'live', label: '数据实时' }
})
const statusClass = computed(() => {
  const key = dataStatus.value.key
  if (key === 'live') return 'is-ok'
  if (key === 'stale') return 'is-warn'
  if (key === 'offline') return 'is-bad'
  return 'is-idle'
})
const isLinkLive = computed(() => backendOnline.value && dataStatus.value.key === 'live')
const lastReportAgo = computed(() => {
  if (dataAge.value === null) return '暂无上报'
  if (dataAge.value < 2) return '刚刚'
  if (dataAge.value < 60) return `${Math.round(dataAge.value)} 秒前`
  if (dataAge.value < 3600) return `${Math.floor(dataAge.value / 60)} 分钟前`
  return `${(dataAge.value / 3600).toFixed(1)} 小时前`
})
const dataStale = computed(() => ['stale', 'offline'].includes(dataStatus.value.key))

function isSensorStale(sensor) {
  if (dataStale.value) return true
  const ts = toNumber(sensor?.time)
  if (!ts) return false
  return Math.max(0, (nowTick.value - ts) / 1000) > staleAfter.value
}

/* ---------------------------------------------------------------- 传感器 */
const temperatureSensor = computed(
  () => overview.value?.sensors?.CurrentTemperature ?? null,
)
const humiditySensor = computed(
  () => overview.value?.sensors?.CurrentHumidity ?? null,
)
const temperatureValue = computed(() => toNumber(temperatureSensor.value?.value))
const humidityValue = computed(() => toNumber(humiditySensor.value?.value))
const thresholds = computed(() => overview.value?.controls?.thresholds ?? {})

const tempMinReported = computed(() => toNumber(thresholds.value.temp_min))
const tempMaxReported = computed(() => toNumber(thresholds.value.temp_threshold))
const humidityMinReported = computed(() => toNumber(thresholds.value.humidity_min))
const humidityMaxReported = computed(() => toNumber(thresholds.value.humidity_max))

const tempRangeHint = computed(() => {
  const min = tempMinReported.value
  const max = tempMaxReported.value
  if (min === null || max === null) return '报警区间等待设备回报'
  return `安全区间 ${min.toFixed(1)} – ${max.toFixed(1)} °C`
})
const humidityRangeHint = computed(() => {
  const min = humidityMinReported.value
  const max = humidityMaxReported.value
  if (min === null || max === null) return '报警区间等待设备回报'
  return `安全区间 ${min.toFixed(1)} – ${max.toFixed(1)} %RH`
})

/* ---------------------------------------------------------------- 历史曲线 */
const historyMinutes = ref(30)
const historyOptions = [15, 30, 60]
const temperatureHistory = ref([])
const humidityHistory = ref([])
const historyLoading = ref(true)
const historyError = ref('')
const historyMeta = ref(null)
let historyRequest = 0

function computeDelta(series, liveValue) {
  if (liveValue === null || !series.length) return null
  const anchorIndex = Math.max(0, series.length - Math.min(series.length, 24))
  const anchor = toNumber(series[anchorIndex]?.value)
  if (anchor === null) return null
  return liveValue - anchor
}

const tempDelta = computed(() => computeDelta(temperatureHistory.value, temperatureValue.value))
const humidityDelta = computed(() => computeDelta(humidityHistory.value, humidityValue.value))

const tempThresholds = computed(() => {
  const list = []
  const min = tempMinReported.value
  const max = tempMaxReported.value
  if (min !== null) list.push({ label: '下限', value: min, color: '#79a3b8' })
  if (max !== null) list.push({ label: '上限', value: max, color: '#cc9066' })
  return list
})
const humidityThresholds = computed(() => {
  const list = []
  const min = humidityMinReported.value
  const max = humidityMaxReported.value
  if (min !== null) list.push({ label: '下限', value: min, color: '#79a3b8' })
  if (max !== null) list.push({ label: '上限', value: max, color: '#79a3b8' })
  return list
})

function normalizeSeries(points) {
  if (!Array.isArray(points)) return []
  const map = new Map()
  for (const point of points) {
    const time = Number(point?.time)
    const value = Number(point?.value)
    if (Number.isFinite(time) && Number.isFinite(value)) map.set(time, { time, value })
  }
  return [...map.values()].sort((a, b) => a.time - b.time)
}

function pruneSeriesToWindow(points, minutes = historyMinutes.value, anchorTime = null) {
  if (!points.length) return []
  const latest = Math.max(
    anchorTime ?? 0,
    points[points.length - 1].time,
    Date.now(),
  )
  const cutoff = latest - minutes * 60 * 1000
  const filtered = points.filter((point) => point.time >= cutoff)
  return filtered.length > 1800 ? filtered.slice(filtered.length - 1800) : filtered
}

async function loadHistory() {
  const requestId = ++historyRequest
  const requestedMinutes = historyMinutes.value
  historyLoading.value = true
  historyError.value = ''
  try {
    const data = await api.history(requestedMinutes)
    if (isUnmounted || requestId !== historyRequest) return
    temperatureHistory.value = pruneSeriesToWindow(
      normalizeSeries(data.series?.CurrentTemperature),
      requestedMinutes,
    )
    humidityHistory.value = pruneSeriesToWindow(
      normalizeSeries(data.series?.CurrentHumidity),
      requestedMinutes,
    )
    historyMeta.value = data
  } catch (error) {
    if (isUnmounted || requestId !== historyRequest) return
    historyError.value = error.message
  } finally {
    if (!isUnmounted && requestId === historyRequest) historyLoading.value = false
  }
}

function changeHistoryRange(minutes) {
  if (minutes === historyMinutes.value) return
  historyMinutes.value = minutes
  // 切换窗口时先清空旧窗口数据，避免请求失败后把旧窗口数据误标成新窗口
  temperatureHistory.value = []
  humidityHistory.value = []
  historyMeta.value = null
  loadHistory()
}

function appendLivePoint(targetRef, time, value) {
  const timestamp = Number(time)
  const numeric = Number(value)
  if (!Number.isFinite(timestamp) || !Number.isFinite(numeric)) return
  const points = [...targetRef.value]
  if (!points.length) {
    targetRef.value = pruneSeriesToWindow([{ time: timestamp, value: numeric }], historyMinutes.value, timestamp)
    return
  }
  const last = points[points.length - 1]
  if (timestamp === last.time) {
    points[points.length - 1] = { time: timestamp, value: numeric }
    targetRef.value = pruneSeriesToWindow(points, historyMinutes.value, timestamp)
    return
  }
  if (timestamp < last.time) {
    if (points.some((point) => point.time === timestamp)) return
    points.push({ time: timestamp, value: numeric })
    points.sort((a, b) => a.time - b.time)
    targetRef.value = pruneSeriesToWindow(points, historyMinutes.value, last.time)
    return
  }
  points.push({ time: timestamp, value: numeric })
  targetRef.value = pruneSeriesToWindow(points, historyMinutes.value, timestamp)
}

function appendLiveReadings(data) {
  const temperature = data?.sensors?.CurrentTemperature
  const humidity = data?.sensors?.CurrentHumidity
  if (temperature?.available && temperature.time) {
    appendLivePoint(temperatureHistory, temperature.time, temperature.value)
  }
  if (humidity?.available && humidity.time) {
    appendLivePoint(humidityHistory, humidity.time, humidity.value)
  }
}

function applyReportedValues(values) {
  if (!values || !overview.value?.controls) return
  overviewEpoch += 1
  const modeChanged =
    'buzzer_mode' in values &&
    values.buzzer_mode !== overview.value.controls.buzzer_mode
  for (const [identifier, value] of Object.entries(values)) {
    if (identifier in overview.value.controls.leds) {
      overview.value.controls.leds[identifier] = value
    } else if (identifier === 'buzzer_mode' || identifier === 'buzzer_active') {
      overview.value.controls[identifier] = value
    } else if (identifier in overview.value.controls.thresholds) {
      overview.value.controls.thresholds[identifier] = value
    }
  }
  // 切换蜂鸣器模式但响应未携带 buzzer_active 时，不把旧模式的输出状态当成新模式实际输出
  if (modeChanged && !('buzzer_active' in values)) {
    overview.value.controls.buzzer_active = null
  }
}

/* ---------------------------------------------------------------- 数据轮询 */
async function refreshOverview({ silent = false } = {}) {
  if (isUnmounted) return
  if (refreshing.value) {
    pendingOverviewRefresh = true
    return
  }
  refreshing.value = true
  const startEpoch = overviewEpoch
  const seq = ++overviewRequestSeq
  try {
    const data = await api.overview()
    if (isUnmounted || seq !== overviewRequestSeq) return
    // 若请求在途期间本地已收到更新的控制确认，丢弃这份滞后快照并立即补一次新查询
    if (startEpoch !== overviewEpoch) {
      pendingOverviewRefresh = true
      return
    }
    overview.value = data
    backendOnline.value = true
    backendChecked.value = true
    globalError.value = ''
    lastOverviewAt.value = Date.now()
    appendLiveReadings(data)
    syncThresholdForm(data.controls)
    checkPending()
  } catch (error) {
    if (isUnmounted || seq !== overviewRequestSeq) return
    backendOnline.value = false
    backendChecked.value = true
    globalError.value = error.message
    if (!silent) notify(error.message, 'error')
  } finally {
    if (!isUnmounted) {
      refreshing.value = false
      loading.value = false
      if (pendingOverviewRefresh) {
        pendingOverviewRefresh = false
        refreshOverview({ silent: true })
      }
    }
  }
}

async function loadHealth() {
  if (isUnmounted) return
  try {
    const data = await api.health()
    if (isUnmounted) return
    health.value = data
    backendOnline.value = true
  } catch (error) {
    if (isUnmounted) return
    backendOnline.value = false
    globalError.value = error.message
  } finally {
    if (!isUnmounted) backendChecked.value = true
  }
}

async function manualRefresh() {
  await Promise.all([loadHealth(), refreshOverview(), loadHistory()])
}

/* ---------------------------------------------------------------- LED 控制 */
const ledUi = reactive(
  Object.fromEntries(
    LEDS.map((led) => [led.id, { phase: 'idle', message: '', target: null, deadline: 0, timer: null }]),
  ),
)

function ledReported(id) {
  const value = overview.value?.controls?.leds?.[id]
  return typeof value === 'boolean' ? value : null
}

function ledBusy(id) {
  return ['sending', 'waiting'].includes(ledUi[id].phase)
}

function scheduleLedClear(id) {
  const ui = ledUi[id]
  if (ui.timer) window.clearTimeout(ui.timer)
  if (isUnmounted) return
  ui.timer = window.setTimeout(() => {
    if (isUnmounted) return
    if (ui.phase === 'success') {
      ui.phase = 'idle'
      ui.message = ''
    }
  }, 6500)
}

function ledSucceeded(id, message = '已执行 · 状态已确认') {
  const ui = ledUi[id]
  ui.phase = 'success'
  ui.message = message
  ui.deadline = 0
  scheduleLedClear(id)
}

function ledFailed(id, message) {
  const ui = ledUi[id]
  if (ui.timer) window.clearTimeout(ui.timer)
  ui.phase = 'error'
  ui.message = message
  ui.deadline = 0
}

async function toggleLed(id) {
  if (ledBusy(id)) return
  const current = ledReported(id)
  if (current === null) {
    notify('设备尚未回报该路灯状态，暂不能下发。', 'error')
    return
  }
  const target = !current
  const ui = ledUi[id]
  if (ui.timer) window.clearTimeout(ui.timer)
  ui.phase = 'sending'
  ui.message = '正在下发指令…'
  ui.target = target
  try {
    const result = await api.setLed(id, target)
    if (isUnmounted) return
    if (!result.ok) {
      ledFailed(id, result.message || '下发失败。')
      notify(result.message || '下发失败。', 'error')
      return
    }
    if (result.report?.confirmed) {
      applyReportedValues(result.report.values)
      ledSucceeded(id)
      notify(`${LEDS.find((led) => led.id === id).label}${target ? '已开启' : '已关闭'}，状态已确认。`, 'success')
      refreshOverview({ silent: true })
      return
    }
    ui.phase = 'waiting'
    ui.message = '设备已回执，等待属性回报…'
    ui.deadline = Date.now() + (Number(result.timeout_seconds) || 10) * 1000
    ensureWaitTimer()
  } catch (error) {
    if (isUnmounted) return
    ledFailed(id, error.message)
    notify(error.message, 'error')
  }
}

function checkLedPending(now) {
  let waiting = false
  for (const led of LEDS) {
    const ui = ledUi[led.id]
    if (ui.phase !== 'waiting') continue
    const reported = ledReported(led.id)
    if (reported === ui.target) {
      ledSucceeded(led.id)
      notify(`${led.label}状态已回报确认。`, 'success')
      continue
    }
    if (now >= ui.deadline) {
      ui.phase = 'error'
      ui.deadline = 0
      const last = reported === null ? '未知' : reported ? '开启' : '关闭'
      ui.message = `等待属性回报超时；设备最后确认状态：${last}`
      notify(`${led.label}等待属性回报超时。`, 'warning')
      continue
    }
    waiting = true
  }
  return waiting
}

/* --------------------------------------------------------------- 蜂鸣器 */
const buzzerUi = reactive({
  phase: 'idle',
  message: '',
  target: null,
  deadline: 0,
  timer: null,
})
const reportedBuzzerMode = computed(() => {
  const value = overview.value?.controls?.buzzer_mode
  return Number.isInteger(value) ? value : null
})
const buzzerActive = computed(() => {
  const value = overview.value?.controls?.buzzer_active
  return typeof value === 'boolean' ? value : null
})
const buzzerModeLabel = computed(() => {
  const mode = reportedBuzzerMode.value
  if (mode === null) return '模式未知'
  return BUZZER_MODES.find((item) => item.value === mode)?.label ?? '模式未知'
})
const buzzerBusy = computed(() => ['sending', 'waiting'].includes(buzzerUi.phase))

function clearBuzzerTimer() {
  if (buzzerUi.timer) {
    window.clearTimeout(buzzerUi.timer)
    buzzerUi.timer = null
  }
}

function buzzerSucceeded(message) {
  buzzerUi.phase = 'success'
  buzzerUi.message = message
  buzzerUi.deadline = 0
  clearBuzzerTimer()
  if (isUnmounted) return
  buzzerUi.timer = window.setTimeout(() => {
    if (isUnmounted) return
    if (buzzerUi.phase === 'success') {
      buzzerUi.phase = 'idle'
      buzzerUi.message = ''
    }
  }, 6500)
}

async function setBuzzer(mode) {
  if (buzzerBusy.value) return
  clearBuzzerTimer()
  buzzerUi.phase = 'sending'
  buzzerUi.message = '正在下发蜂鸣器模式…'
  buzzerUi.target = mode
  try {
    const result = await api.setBuzzer(mode)
    if (isUnmounted) return
    if (!result.ok) {
      buzzerUi.phase = 'error'
      buzzerUi.message = result.message || '下发失败。'
      notify(result.message || '下发失败。', 'error')
      return
    }
    if (result.report?.confirmed) {
      applyReportedValues(result.report.values)
      buzzerSucceeded('模式已确认 · 实际输出以设备回报为准')
      notify('蜂鸣器模式已确认。', 'success')
      refreshOverview({ silent: true })
      return
    }
    buzzerUi.phase = 'waiting'
    buzzerUi.message = '设备已回执，等待模式回报…'
    buzzerUi.deadline = Date.now() + (Number(result.timeout_seconds) || 10) * 1000
    ensureWaitTimer()
  } catch (error) {
    if (isUnmounted) return
    buzzerUi.phase = 'error'
    buzzerUi.message = error.message
    notify(error.message, 'error')
  }
}

function checkBuzzerPending(now) {
  if (buzzerUi.phase !== 'waiting') return false
  if (reportedBuzzerMode.value === buzzerUi.target) {
    buzzerSucceeded('模式已确认 · 实际输出以设备回报为准')
    notify('蜂鸣器模式已回报确认。', 'success')
    return false
  }
  if (now >= buzzerUi.deadline) {
    buzzerUi.phase = 'error'
    buzzerUi.deadline = 0
    buzzerUi.message = `等待模式回报超时；设备最后确认模式：${buzzerModeLabel.value}`
    notify('蜂鸣器等待模式回报超时。', 'warning')
    return false
  }
  return true
}

/* --------------------------------------------------------------- 阈值表单 */
const thresholdForm = reactive({
  temp_min: '',
  temp_threshold: '',
  humidity_min: '',
  humidity_max: '',
})
const thresholdErrors = reactive({})
const thresholdDirty = ref(false)
const thresholdSaving = ref(false)
const thresholdPending = ref(null)
const thresholdFeedback = reactive({ tone: '', text: '' })
const lastThresholds = ref(null)
const thresholdLocked = computed(
  () => thresholdSaving.value || thresholdPending.value?.phase === 'waiting',
)

function buildRangePreview(minRaw, maxRaw, liveVal, scaleMax) {
  const lo = toNumber(minRaw)
  const hi = toNumber(maxRaw)
  const clampPct = (v) => Math.max(0, Math.min(100, (v / scaleMax) * 100))
  const validBand = lo !== null && hi !== null && lo <= hi
  const start = validBand ? Math.round(clampPct(lo) * 100) / 100 : 0
  const end = validBand ? Math.round(clampPct(hi) * 100) / 100 : 0
  const width = validBand ? Math.max(0, Math.min(100 - start, Math.round((end - start) * 100) / 100)) : 0
  return {
    bandStyle: validBand
      ? {
          left: `${start.toFixed(2)}%`,
          width: `${width.toFixed(2)}%`,
        }
      : { left: '0%', width: '0%' },
    pinStyle: liveVal !== null ? { left: `${clampPct(liveVal).toFixed(2)}%` } : null,
  }
}

const tempPreview = computed(() =>
  buildRangePreview(thresholdForm.temp_min, thresholdForm.temp_threshold, temperatureValue.value, 50),
)
const humidityPreview = computed(() =>
  buildRangePreview(thresholdForm.humidity_min, thresholdForm.humidity_max, humidityValue.value, 100),
)

function syncThresholdForm(controls, force = false) {
  const reported = controls?.thresholds
  if (!reported) return
  lastThresholds.value = { ...reported }
  if (!force && (thresholdDirty.value || thresholdLocked.value)) return
  for (const field of THRESHOLD_FIELDS) {
    const value = toNumber(reported[field])
    thresholdForm[field] = value === null ? '' : value.toFixed(1)
  }
}

function clearThresholdErrors() {
  for (const key of Object.keys(thresholdErrors)) delete thresholdErrors[key]
}

function setThresholdErrors(errors) {
  clearThresholdErrors()
  Object.assign(thresholdErrors, errors)
}

function markThresholdDirty(field) {
  thresholdDirty.value = true
  delete thresholdErrors[field]
  if (!thresholdLocked.value) {
    thresholdFeedback.tone = ''
    thresholdFeedback.text = ''
  }
}

function resetThresholdForm() {
  if (thresholdLocked.value) return
  thresholdDirty.value = false
  clearThresholdErrors()
  thresholdFeedback.tone = ''
  thresholdFeedback.text = ''
  syncThresholdForm(overview.value?.controls, true)
}

function validateThresholdForm() {
  const errors = {}
  const parsed = {}
  for (const field of THRESHOLD_FIELDS) {
    const meta = THRESHOLD_META[field]
    const raw = String(thresholdForm[field] ?? '').trim()
    if (raw === '') {
      errors[field] = `请输入${meta.label}`
      continue
    }
    const value = Number(raw)
    if (!Number.isFinite(value)) {
      errors[field] = `${meta.label}必须是数字`
      continue
    }
    if (Math.abs(value * 10 - Math.round(value * 10)) > 1e-7) {
      errors[field] = `${meta.label}最多保留 1 位小数`
      continue
    }
    if (value < meta.min || value > meta.max) {
      errors[field] = `${meta.label}必须在 ${meta.min}–${meta.max} ${meta.unit} 之间`
      continue
    }
    parsed[field] = Number(value.toFixed(1))
  }
  if (parsed.temp_min !== undefined && parsed.temp_threshold !== undefined) {
    if (parsed.temp_min > parsed.temp_threshold) {
      errors.temp_min = '温度下限不能高于温度上限'
    }
  }
  if (parsed.humidity_min !== undefined && parsed.humidity_max !== undefined) {
    if (parsed.humidity_min > parsed.humidity_max) {
      errors.humidity_min = '湿度下限不能高于湿度上限'
    }
  }
  setThresholdErrors(errors)
  return Object.keys(errors).length ? null : parsed
}

function applyReportedThresholds(values) {
  for (const field of THRESHOLD_FIELDS) {
    const value = toNumber(values?.[field])
    if (value !== null) thresholdForm[field] = value.toFixed(1)
  }
  thresholdDirty.value = false
}

async function saveThresholds() {
  if (thresholdSaving.value || thresholdPending.value?.phase === 'waiting') return
  const payload = validateThresholdForm()
  if (!payload) {
    thresholdFeedback.tone = 'error'
    thresholdFeedback.text = '请先修正标红的输入项。'
    return
  }
  thresholdSaving.value = true
  thresholdFeedback.tone = 'pending'
  thresholdFeedback.text = '四项阈值正在一次提交…'
  try {
    const result = await api.setThresholds(payload)
    if (isUnmounted) return
    if (!result.ok) {
      thresholdSaving.value = false
      thresholdFeedback.tone = 'error'
      thresholdFeedback.text = result.message || '阈值保存失败。'
      notify(result.message || '阈值保存失败。', 'error')
      return
    }
    if (result.report?.confirmed) {
      thresholdSaving.value = false
      applyReportedValues(result.report.values)
      applyReportedThresholds(result.report.values)
      thresholdFeedback.tone = 'success'
      thresholdFeedback.text = '保存成功，设备四项阈值均已回报确认。'
      notify('报警阈值已保存并确认。', 'success')
      refreshOverview({ silent: true })
      return
    }
    thresholdSaving.value = false
    thresholdFeedback.tone = 'pending'
    thresholdFeedback.text = '设备已回执，等待四项阈值属性回报…'
    thresholdPending.value = {
      phase: 'waiting',
      expected: { ...payload },
      deadline: Date.now() + (Number(result.timeout_seconds) || 10) * 1000,
    }
    ensureWaitTimer()
  } catch (error) {
    if (isUnmounted) return
    thresholdSaving.value = false
    thresholdFeedback.tone = 'error'
    thresholdFeedback.text = error.message
    if (error instanceof ApiError && error.payload?.error?.fields) {
      const mapped = {}
      for (const [key, message] of Object.entries(error.payload.error.fields)) {
        mapped[key.split('.').pop()] = String(message)
      }
      setThresholdErrors(mapped)
    }
    notify(error.message, 'error')
  }
}

function checkThresholdPending(now) {
  const pending = thresholdPending.value
  if (!pending || pending.phase !== 'waiting') return false
  const actual = overview.value?.controls?.thresholds
  const matched =
    actual &&
    THRESHOLD_FIELDS.every((field) => {
      const reported = toNumber(actual[field])
      const expected = toNumber(pending.expected[field])
      return reported !== null && expected !== null && Math.abs(reported - expected) <= 0.05
    })
  if (matched) {
    thresholdPending.value = null
    applyReportedThresholds(actual)
    thresholdFeedback.tone = 'success'
    thresholdFeedback.text = '保存成功，设备四项阈值均已回报确认。'
    notify('报警阈值已保存并确认。', 'success')
    return false
  }
  if (now >= pending.deadline) {
    thresholdPending.value = null
    thresholdFeedback.tone = 'error'
    thresholdFeedback.text = '等待阈值属性回报超时。设备最后确认值已保留，可重试保存。'
    notify('等待阈值属性回报超时。', 'warning')
    return false
  }
  return true
}

/* --------------------------------------------------------------- 等待计时器 */
function hasPending() {
  return (
    LEDS.some((led) => ledUi[led.id].phase === 'waiting') ||
    buzzerUi.phase === 'waiting' ||
    thresholdPending.value?.phase === 'waiting'
  )
}

function checkPending() {
  const now = Date.now()
  checkLedPending(now)
  checkBuzzerPending(now)
  checkThresholdPending(now)
}

function stopWaitTimer() {
  if (waitTimer) {
    window.clearInterval(waitTimer)
    waitTimer = null
  }
}

function ensureWaitTimer() {
  if (isUnmounted || waitTimer) return
  waitTimer = window.setInterval(waitTick, 1200)
  waitTick()
}

async function waitTick() {
  if (isUnmounted) {
    stopWaitTimer()
    return
  }
  const now = Date.now()
  checkPending()
  if (hasPending() && now - lastOverviewAt.value > 1400) {
    await refreshOverview({ silent: true })
    if (isUnmounted) return
    checkPending()
  }
  if (!hasPending()) stopWaitTimer()
}

/* --------------------------------------------------------------- 生命周期 */
function onVisibilityChange() {
  if (!isUnmounted && !document.hidden) {
    refreshOverview({ silent: true })
  }
}

onMounted(async () => {
  await loadHealth()
  if (isUnmounted) return
  await Promise.all([refreshOverview(), loadHistory()])
  if (isUnmounted) return
  pollTimer = window.setInterval(() => refreshOverview({ silent: true }), 5000)
  clockTimer = window.setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onBeforeUnmount(() => {
  isUnmounted = true
  pendingOverviewRefresh = false
  if (pollTimer) window.clearInterval(pollTimer)
  if (clockTimer) window.clearInterval(clockTimer)
  stopWaitTimer()
  for (const timer of toastTimers.values()) window.clearTimeout(timer)
  toastTimers.clear()
  for (const led of LEDS) {
    if (ledUi[led.id].timer) window.clearTimeout(ledUi[led.id].timer)
  }
  clearBuzzerTimer()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <ParticleBackdrop />
  <div class="app-shell">
    <header class="topbar">
      <div class="brand">
        <div class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 36 36" fill="none">
            <rect x="2" y="2" width="32" height="32" rx="8" stroke="currentColor" stroke-width="1.2" opacity="0.28" />
            <path d="M11 23V18M16 23V14M21 23V16M26 23V12" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" />
          </svg>
        </div>
        <div class="brand-copy">
          <h1>云岚环境监控中枢</h1>
          <p class="eyebrow">STM32F407 · OneNET 物模型控制台</p>
        </div>
      </div>

      <div class="top-status">
        <span class="status-chip" :class="backendOnline ? 'is-ok' : backendChecked ? 'is-bad' : 'is-idle'">
          <i aria-hidden="true"></i>{{ backendOnline ? '后端已连接' : backendChecked ? '后端未连接' : '正在连接' }}
        </span>
        <span class="status-chip" :class="statusClass" :title="`最后上报：${formatFullTime(lastReportTime)}`">
          <i aria-hidden="true"></i>{{ dataStatus.label }}
        </span>
        <span class="time-chip">
          <span class="time-label">最后上报</span>
          <strong>{{ formatTime(lastReportTime) }}</strong>
          <small>{{ lastReportAgo }}</small>
        </span>
        <button
          type="button"
          class="refresh-btn"
          :class="{ spinning: refreshing }"
          :disabled="refreshing"
          title="立即同步最新数据"
          aria-label="立即同步最新数据"
          @click="manualRefresh"
        >
          <svg viewBox="0 0 20 20" fill="none" aria-hidden="true">
            <path
              d="M16.2 10a6.2 6.2 0 1 1-1.56-4.12M16.2 4.2v3.1h-3.1"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </button>
      </div>

      <div class="identity">
        <span class="identity-dot" :class="{ live: isLinkLive }" aria-hidden="true"></span>
        <div class="identity-copy">
          <strong>{{ deviceName }}</strong>
          <span class="identity-product">{{ productId }}</span>
        </div>
      </div>
    </header>

    <div v-if="isMock" class="mock-banner" data-testid="mock-banner">
      <span class="mock-flag"><i aria-hidden="true"></i>模拟数据 · MOCK</span>
      <p>当前为本地模拟模式：温湿度、回执与设备状态均由模拟器生成，不会访问 OneNET，也不会控制真实开发板。</p>
      <span class="mock-code">SIM / 407</span>
    </div>

    <div v-if="globalError" class="error-banner" role="alert">
      <div class="error-icon" aria-hidden="true">!</div>
      <div class="error-copy">
        <strong>数据链路异常</strong>
        <p>{{ globalError }}</p>
      </div>
      <button type="button" class="btn-ghost small" :disabled="refreshing" @click="manualRefresh">
        {{ refreshing ? '重试中…' : '重新连接' }}
      </button>
    </div>

    <main class="layout">
      <section class="left-column" aria-label="实时读数与历史曲线">
        <div class="metrics-grid">
          <MetricCard
            title="当前温度"
            code="TEMP / 01"
            accent="temp"
            :value="temperatureValue"
            unit="°C"
            :time="temperatureSensor?.time"
            :stale="temperatureValue !== null && isSensorStale(temperatureSensor)"
            :hint="tempRangeHint"
            :history-count="temperatureHistory.length"
            :min-threshold="tempMinReported"
            :max-threshold="tempMaxReported"
            :scale-min="0"
            :scale-max="50"
            :delta="tempDelta"
          />
          <MetricCard
            title="当前湿度"
            code="HUMID / 02"
            accent="humidity"
            :value="humidityValue"
            unit="%RH"
            :time="humiditySensor?.time"
            :stale="humidityValue !== null && isSensorStale(humiditySensor)"
            :hint="humidityRangeHint"
            :history-count="humidityHistory.length"
            :min-threshold="humidityMinReported"
            :max-threshold="humidityMaxReported"
            :scale-min="0"
            :scale-max="100"
            :delta="humidityDelta"
          />
        </div>

        <div v-if="historyError" class="inline-error" role="alert">
          <span>历史曲线读取失败：{{ historyError }}</span>
          <button type="button" class="text-button" @click="loadHistory">重试</button>
        </div>

        <div class="range-row">
          <div class="range-left">
            <span class="range-label">时间窗口</span>
            <div class="range-buttons" role="group" aria-label="历史时间范围">
              <button
                v-for="option in historyOptions"
                :key="option"
                type="button"
                class="range-button"
                :class="{ active: historyMinutes === option }"
                :aria-pressed="historyMinutes === option"
                @click="changeHistoryRange(option)"
              >
                {{ option }} 分钟
              </button>
            </div>
          </div>
          <span class="range-hint">按设备上报时间 · 单页 ≤ 100 条</span>
        </div>

        <article class="panel chart-panel">
          <HistoryChart
            title="温度趋势"
            subtitle="TEMPERATURE"
            unit="°C"
            color="#f5bb82"
            raw-color="#c98e62"
            :data="temperatureHistory"
            :thresholds="tempThresholds"
            :loading="historyLoading"
            :range-label="`${historyMinutes} MIN`"
          />
        </article>

        <article class="panel chart-panel">
          <HistoryChart
            title="湿度趋势"
            subtitle="HUMIDITY"
            unit="%RH"
            color="#a6cfe2"
            raw-color="#769fb4"
            :data="humidityHistory"
            :thresholds="humidityThresholds"
            :loading="historyLoading"
            :range-label="`${historyMinutes} MIN`"
          />
        </article>
      </section>

      <aside class="right-column" aria-label="设备状态与控制">
        <!-- 动态数据链路可视化 -->
        <section class="panel link-panel" :class="{ 'is-live': isLinkLive }">
          <header class="panel-head">
            <div class="panel-title">
              <span class="panel-index">LINK</span>
              <h2>实时数据链路</h2>
            </div>
            <span class="panel-pill" :class="{ live: isLinkLive }">
              <i aria-hidden="true"></i>{{ isMock ? 'SIMULATED' : 'ONENET CLOUD' }}
            </span>
          </header>

          <div class="pipeline" aria-label="数据流向">
            <div class="pipe-track" aria-hidden="true"></div>
            <div class="pipe-node">
              <span class="node-core"></span>
              <strong>DHT11</strong>
              <small>采集</small>
            </div>
            <div class="pipe-node">
              <span class="node-core"></span>
              <strong>STM32</strong>
              <small>控制</small>
            </div>
            <div class="pipe-node">
              <span class="node-core"></span>
              <strong>OneNET</strong>
              <small>云端</small>
            </div>
            <div class="pipe-node">
              <span class="node-core"></span>
              <strong>中枢</strong>
              <small>交互</small>
            </div>
          </div>

          <div class="link-rows">
            <div class="link-row">
              <span class="link-tag up">上行</span>
              <p>DHT11 → STM32 → OneNET</p>
              <em>约 5 秒</em>
            </div>
            <div class="link-row">
              <span class="link-tag down">下行</span>
              <p>浏览器 → 后端 → OneNET → STM32</p>
              <em>属性确认</em>
            </div>
          </div>

          <div class="link-meta">
            <span>最后上报 {{ formatFullTime(lastReportTime) }}</span>
            <strong>{{ lastReportAgo }}</strong>
          </div>
          <p class="link-note">以最后上报时间判断在线新鲜度（超过 {{ staleAfter }} 秒标记陈旧）。</p>
        </section>

        <!-- 三路发光灯光控制 -->
        <section class="panel control-panel">
          <header class="panel-head">
            <div class="panel-title">
              <span class="panel-index">01</span>
              <h2>三路板载灯光</h2>
            </div>
            <span class="panel-note">独立下发</span>
          </header>

          <div class="led-list">
            <div
              v-for="led in LEDS"
              :key="led.id"
              class="led-item"
              :class="[led.tone, { 'is-on': ledReported(led.id) === true, 'is-busy': ledBusy(led.id) }]"
            >
              <div class="led-main-row">
                <div class="led-identity">
                  <span class="led-lamp" aria-hidden="true"></span>
                  <div class="led-copy">
                    <strong>{{ led.label }}</strong>
                    <span>{{ led.code }} · {{ led.pin }}</span>
                  </div>
                </div>

                <div class="led-right">
                  <span class="led-state" :class="{ on: ledReported(led.id) === true }">
                    <i aria-hidden="true"></i>
                    {{ ledReported(led.id) === null ? '等待回报' : ledReported(led.id) ? '已开启' : '已关闭' }}
                  </span>
                  <button
                    type="button"
                    class="switch"
                    role="switch"
                    :aria-checked="ledReported(led.id) === true"
                    :aria-label="`${led.label}开关`"
                    :disabled="ledBusy(led.id) || ledReported(led.id) === null"
                    :class="{ on: ledReported(led.id) === true }"
                    @click="toggleLed(led.id)"
                  >
                    <span class="switch-track"><span class="switch-knob"></span></span>
                  </button>
                </div>
              </div>

              <p v-if="ledUi[led.id].message" class="action-note" :class="`tone-${ledUi[led.id].phase}`">
                <span v-if="['sending', 'waiting'].includes(ledUi[led.id].phase)" class="mini-spinner" aria-hidden="true"></span>
                {{ ledUi[led.id].message }}
              </p>
            </div>
          </div>
          <p class="panel-footnote">开关仅提交对应一路字段；显示状态严格以设备回报为准，不做假翻转。</p>
        </section>

        <!-- 声学蜂鸣器模块 -->
        <section class="panel buzzer-panel" :class="{ 'is-ringing': buzzerActive === true }">
          <header class="panel-head">
            <div class="panel-title">
              <span class="panel-index">02</span>
              <h2>蜂鸣器告警</h2>
            </div>
            <span class="panel-note">PG7 · buzzer_mode</span>
          </header>

          <div class="mode-grid" role="radiogroup" aria-label="蜂鸣器模式">
            <button
              v-for="mode in BUZZER_MODES"
              :key="mode.value"
              type="button"
              role="radio"
              class="mode-button"
              :class="{ active: reportedBuzzerMode === mode.value }"
              :aria-checked="reportedBuzzerMode === mode.value"
              :disabled="buzzerBusy || reportedBuzzerMode === null"
              @click="setBuzzer(mode.value)"
            >
              <span class="mode-index">0{{ mode.value }}</span>
              <strong>{{ mode.label }}</strong>
              <small>{{ mode.desc }}</small>
            </button>
          </div>

          <div class="buzzer-live" :class="{ ringing: buzzerActive === true }">
            <div class="buzzer-live-left">
              <div class="soundwave" :class="{ active: buzzerActive === true }" aria-hidden="true">
                <span></span><span></span><span></span><span></span><span></span>
              </div>
              <div>
                <span class="live-label">实际输出</span>
                <strong :class="{ ringing: buzzerActive === true }">
                  {{ buzzerActive === null ? '等待回报' : buzzerActive ? '正在鸣响' : '静音' }}
                </strong>
              </div>
            </div>
            <span class="buzzer-pill" :class="{ active: buzzerActive === true }">
              <i aria-hidden="true"></i>{{ buzzerModeLabel }}
            </span>
          </div>

          <p v-if="buzzerUi.message" class="action-note" :class="`tone-${buzzerUi.phase}`">
            <span v-if="['sending', 'waiting'].includes(buzzerUi.phase)" class="mini-spinner" aria-hidden="true"></span>
            {{ buzzerUi.message }}
          </p>
          <p class="panel-footnote">自动报警模式下，温湿度任一越界即鸣响；实际状态以设备回报为准。</p>
        </section>

        <!-- 报警阈值面板 -->
        <section class="panel threshold-panel">
          <header class="panel-head">
            <div class="panel-title">
              <span class="panel-index">03</span>
              <h2>报警阈值</h2>
            </div>
            <span class="panel-note">四项批量提交</span>
          </header>

          <form class="threshold-form" novalidate @submit.prevent="saveThresholds">
            <fieldset class="threshold-group" :disabled="thresholdLocked">
              <div class="threshold-group-head">
                <span class="group-title"><i class="dot-temp" aria-hidden="true"></i>温度区间</span>
                <em>0 – 50 °C</em>
              </div>
              <div class="mini-range-bar temp" aria-hidden="true">
                <span class="mini-range-band" :style="tempPreview.bandStyle"></span>
                <span v-if="tempPreview.pinStyle" class="mini-range-pin" :style="tempPreview.pinStyle"></span>
              </div>
              <div class="threshold-inputs">
                <label class="field">
                  <span>下限</span>
                  <span class="input-wrap" :class="{ invalid: thresholdErrors.temp_min }">
                    <input
                      v-model="thresholdForm.temp_min"
                      type="number"
                      inputmode="decimal"
                      min="0"
                      max="50"
                      step="0.1"
                      aria-label="温度报警下限"
                      :aria-invalid="Boolean(thresholdErrors.temp_min)"
                      @input="markThresholdDirty('temp_min')"
                    />
                    <em>°C</em>
                  </span>
                </label>
                <span class="range-dash" aria-hidden="true">–</span>
                <label class="field">
                  <span>上限</span>
                  <span class="input-wrap" :class="{ invalid: thresholdErrors.temp_threshold }">
                    <input
                      v-model="thresholdForm.temp_threshold"
                      type="number"
                      inputmode="decimal"
                      min="0"
                      max="50"
                      step="0.1"
                      aria-label="温度报警上限"
                      :aria-invalid="Boolean(thresholdErrors.temp_threshold)"
                      @input="markThresholdDirty('temp_threshold')"
                    />
                    <em>°C</em>
                  </span>
                </label>
              </div>
              <p v-if="thresholdErrors.temp_min" class="field-error">{{ thresholdErrors.temp_min }}</p>
              <p v-if="thresholdErrors.temp_threshold" class="field-error">{{ thresholdErrors.temp_threshold }}</p>
            </fieldset>

            <fieldset class="threshold-group" :disabled="thresholdLocked">
              <div class="threshold-group-head">
                <span class="group-title"><i class="dot-humid" aria-hidden="true"></i>湿度区间</span>
                <em>0 – 100 %RH</em>
              </div>
              <div class="mini-range-bar humid" aria-hidden="true">
                <span class="mini-range-band" :style="humidityPreview.bandStyle"></span>
                <span v-if="humidityPreview.pinStyle" class="mini-range-pin" :style="humidityPreview.pinStyle"></span>
              </div>
              <div class="threshold-inputs">
                <label class="field">
                  <span>下限</span>
                  <span class="input-wrap" :class="{ invalid: thresholdErrors.humidity_min }">
                    <input
                      v-model="thresholdForm.humidity_min"
                      type="number"
                      inputmode="decimal"
                      min="0"
                      max="100"
                      step="0.1"
                      aria-label="湿度报警下限"
                      :aria-invalid="Boolean(thresholdErrors.humidity_min)"
                      @input="markThresholdDirty('humidity_min')"
                    />
                    <em>%RH</em>
                  </span>
                </label>
                <span class="range-dash" aria-hidden="true">–</span>
                <label class="field">
                  <span>上限</span>
                  <span class="input-wrap" :class="{ invalid: thresholdErrors.humidity_max }">
                    <input
                      v-model="thresholdForm.humidity_max"
                      type="number"
                      inputmode="decimal"
                      min="0"
                      max="100"
                      step="0.1"
                      aria-label="湿度报警上限"
                      :aria-invalid="Boolean(thresholdErrors.humidity_max)"
                      @input="markThresholdDirty('humidity_max')"
                    />
                    <em>%RH</em>
                  </span>
                </label>
              </div>
              <p v-if="thresholdErrors.humidity_min" class="field-error">{{ thresholdErrors.humidity_min }}</p>
              <p v-if="thresholdErrors.humidity_max" class="field-error">{{ thresholdErrors.humidity_max }}</p>
            </fieldset>

            <p v-if="thresholdFeedback.text" class="action-note threshold-feedback" :class="`tone-${thresholdFeedback.tone}`">
              <span v-if="['pending'].includes(thresholdFeedback.tone)" class="mini-spinner" aria-hidden="true"></span>
              {{ thresholdFeedback.text }}
            </p>

            <div class="threshold-actions">
              <button
                type="button"
                class="btn-ghost"
                :disabled="thresholdLocked"
                @click="resetThresholdForm"
              >
                恢复设备值
              </button>
              <button
                type="submit"
                class="btn-primary"
                :disabled="!thresholdDirty || thresholdLocked"
              >
                <span v-if="thresholdSaving" class="mini-spinner dark" aria-hidden="true"></span>
                {{ thresholdSaving ? '提交中…' : '保存阈值' }}
              </button>
            </div>
            <p class="panel-footnote">轮询刷新期间不会覆盖正在编辑的输入；保存时四项一次性提交。</p>
          </form>
        </section>
      </aside>
    </main>

    <footer class="app-footer">
      <span>数据源：{{ overview?.source_label || (isMock ? '模拟数据' : 'OneNET 物模型') }} · 轮询 5 秒 · 历史分页 ≤ 100 条/页</span>
      <span class="footer-code">{{ isMock ? 'SIMULATION' : 'ONENET' }} · v2.1</span>
    </footer>

    <div class="toast-stack" aria-live="polite">
      <transition-group name="toast">
        <div v-for="toast in toasts" :key="toast.id" class="toast" :class="`toast-${toast.tone}`">
          <span class="toast-dot" aria-hidden="true"></span>
          <span>{{ toast.message }}</span>
        </div>
      </transition-group>
    </div>
  </div>
</template>

<style scoped>
/* ================================================================ 容器 */
.app-shell {
  position: relative;
  z-index: 1;
  width: min(1480px, 100%);
  margin: 0 auto;
  padding: 20px 28px 32px;
}

/* ================================================================ 清澈烟熏玻璃顶栏 */
.topbar {
  position: relative;
  overflow: hidden;
  display: grid;
  grid-template-columns: minmax(240px, 1fr) auto auto;
  align-items: center;
  gap: 20px;
  padding: 13px 20px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-subtle);
  background: var(--glass-surface);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  box-shadow: var(--glass-shadow);
}

.topbar::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: var(--glass-sheen);
  pointer-events: none;
}

.topbar > * {
  position: relative;
  z-index: 1;
}

.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.brand-mark {
  width: 36px;
  height: 36px;
  color: var(--text-primary);
  display: grid;
  place-items: center;
  flex: 0 0 auto;
}

.brand-mark svg {
  width: 36px;
  height: 36px;
}

.brand-copy {
  min-width: 0;
}

.brand h1 {
  margin: 0;
  font-size: clamp(18px, 1.5vw, 21px);
  font-weight: 500;
  letter-spacing: 0.02em;
  line-height: 1.2;
  color: var(--text-primary);
  white-space: nowrap;
}

.eyebrow {
  margin: 2px 0 0;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.top-status {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.status-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 29px;
  padding: 0 12px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border-subtle);
  background: rgba(255, 255, 255, 0.045);
  box-shadow: var(--glass-shadow-sm);
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.status-chip i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-muted);
}

.status-chip.is-ok i {
  background: var(--accent-ok);
}

.status-chip.is-warn {
  border-color: rgba(191, 164, 117, 0.28);
  color: var(--accent-warn);
}

.status-chip.is-warn i {
  background: var(--accent-warn);
}

.status-chip.is-bad {
  border-color: rgba(198, 107, 107, 0.34);
  color: var(--accent-danger);
}

.status-chip.is-bad i {
  background: var(--accent-danger);
}

.time-chip {
  display: inline-flex;
  align-items: baseline;
  gap: 7px;
  height: 29px;
  padding: 0 12px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border-subtle);
  background: rgba(255, 255, 255, 0.035);
  box-shadow: var(--glass-shadow-sm);
  font-size: 11px;
  color: var(--text-muted);
  white-space: nowrap;
}

.time-chip strong {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 500;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.time-chip small {
  font-size: 11px;
  color: var(--text-secondary);
}

.refresh-btn {
  width: 29px;
  height: 29px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  border: 1px solid var(--border-subtle);
  background: rgba(255, 255, 255, 0.045);
  box-shadow: var(--glass-shadow-sm);
  color: var(--text-secondary);
  cursor: pointer;
  transition: border-color 0.2s ease, color 0.2s ease, background 0.2s ease, transform 0.15s ease;
}

.refresh-btn:active:not(:disabled) {
  transform: scale(0.94);
}

.refresh-btn:hover:not(:disabled) {
  border-color: var(--border-default);
  color: var(--text-primary);
  background: var(--bg-hover);
}

.refresh-btn svg {
  width: 14px;
  height: 14px;
}

.refresh-btn.spinning svg {
  animation: spin 0.9s linear infinite;
}

.identity {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  padding-left: 16px;
  border-left: 1px solid var(--border-subtle);
}

.identity-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-muted);
}

.identity-dot.live {
  background: var(--accent-ok);
}

.identity-copy {
  display: flex;
  flex-direction: column;
  text-align: right;
}

.identity-copy strong {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 500;
  color: var(--text-primary);
}

.identity-product {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
}

/* ================================================================ 模拟模式液态玻璃条 */
.mock-banner {
  position: relative;
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 14px;
  padding: 10px 16px;
  border-radius: var(--radius-md);
  border: 1px solid rgba(204, 176, 128, 0.28);
  background: linear-gradient(135deg, rgba(204, 176, 128, 0.11), rgba(255, 255, 255, 0.025) 55%, rgba(204, 176, 128, 0.08));
  backdrop-filter: var(--glass-blur-sm);
  -webkit-backdrop-filter: var(--glass-blur-sm);
  box-shadow: var(--glass-shadow-sm);
}

.mock-flag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 500;
  color: var(--accent-warn);
  white-space: nowrap;
}

.mock-flag i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent-warn);
}

.mock-banner p {
  margin: 0;
  flex: 1 1 0;
  min-width: 0;
  font-size: 12px;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}

.mock-code {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
  white-space: nowrap;
}

/* 错误横幅 */
.error-banner {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 14px;
  margin-top: 14px;
  padding: 12px 16px;
  border-radius: var(--radius-md);
  border: 1px solid rgba(198, 107, 107, 0.32);
  background: rgba(198, 107, 107, 0.08);
}

.error-icon {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: rgba(198, 107, 107, 0.2);
  color: var(--accent-danger);
  font-size: 12px;
  font-weight: 600;
  flex: 0 0 auto;
}

.error-copy {
  flex: 1 1 180px;
  min-width: 0;
}

.error-copy strong {
  display: block;
  font-size: 13px;
  color: var(--text-primary);
}

.error-copy p {
  margin: 2px 0 0;
  font-size: 12px;
  color: #d9a0a0;
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* ================================================================ 两栏布局 */
.layout {
  display: grid;
  grid-template-columns: minmax(0, 1.58fr) minmax(340px, 0.92fr);
  gap: 18px;
  margin-top: 18px;
  align-items: start;
}

.left-column,
.right-column {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.metrics-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

/* ================================================================ 清澈玻璃主卡片 */
.panel {
  position: relative;
  overflow: hidden;
  padding: 18px 20px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-subtle);
  background: var(--glass-surface);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  box-shadow: var(--glass-shadow);
  transition: border-color 0.24s ease, background 0.24s ease;
}

.panel::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: var(--glass-sheen);
  pointer-events: none;
  z-index: 0;
}

.panel > * {
  position: relative;
  z-index: 1;
}

.panel:hover {
  border-color: var(--border-default);
  background: var(--glass-surface-hover);
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.panel-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.panel-index {
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.08em;
  color: var(--text-muted);
}

.panel-head h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 500;
  color: var(--text-primary);
}

.panel-note {
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.panel-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.06em;
  color: var(--text-secondary);
}

.panel-pill i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--text-muted);
}

.panel-pill.live i {
  background: var(--accent-ok);
}

.panel-footnote {
  margin: 12px 0 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--text-muted);
}

/* ================================================================ 时间范围分段 */
.range-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.range-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.range-label {
  font-size: 12px;
  color: var(--text-muted);
}

.range-buttons {
  display: inline-flex;
  padding: 3px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--border-subtle);
  background: var(--glass-surface);
  backdrop-filter: var(--glass-blur-sm);
  -webkit-backdrop-filter: var(--glass-blur-sm);
  box-shadow: var(--glass-shadow-sm);
}

.range-button {
  height: 28px;
  padding: 0 13px;
  border: none;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
  transition: background 0.18s ease, color 0.18s ease, box-shadow 0.18s ease;
}

.range-button:hover {
  color: var(--text-primary);
}

.range-button.active {
  background: rgba(255, 255, 255, 0.12);
  color: var(--text-primary);
  box-shadow: var(--glass-shadow-sm);
}

.range-hint {
  font-size: 11px;
  color: var(--text-muted);
}

.inline-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  border: 1px solid rgba(198, 107, 107, 0.3);
  background: rgba(198, 107, 107, 0.08);
  font-size: 12px;
  color: #dca5a5;
}

.inline-error > span {
  flex: 1 1 180px;
  min-width: 0;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.text-button {
  border: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
}

/* ================================================================ 数据链路示意图 */
.pipeline {
  position: relative;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  padding: 12px 8px 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-inset);
  margin-bottom: 10px;
}

.pipe-track {
  position: absolute;
  top: 19px;
  left: 14%;
  right: 14%;
  height: 1px;
  background: rgba(255, 255, 255, 0.1);
}

.pipe-node {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 3px;
}

.node-core {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: var(--bg-inset);
  display: grid;
  place-items: center;
}

.node-core::after {
  content: '';
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--text-muted);
}

.link-panel.is-live .node-core {
  border-color: rgba(107, 163, 134, 0.55);
}

.link-panel.is-live .node-core::after {
  background: var(--accent-ok);
}

.pipe-node strong {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 500;
  color: var(--text-primary);
}

.pipe-node small {
  font-size: 10px;
  color: var(--text-muted);
}

.link-rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.link-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-inset);
  border: 1px solid rgba(255, 255, 255, 0.045);
}

.link-tag {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.link-row p {
  margin: 0;
  flex: 1 1 auto;
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.link-row em {
  font-style: normal;
  font-size: 11px;
  color: var(--text-muted);
  white-space: nowrap;
}

.link-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--border-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.link-meta strong {
  font-weight: 500;
  color: var(--text-secondary);
}

.link-note {
  margin: 6px 0 0;
  font-size: 11px;
  color: var(--text-muted);
}

/* ================================================================ 三路灯光 */
.led-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.led-item {
  --led-color: #c25e5e;
  padding: 11px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-inset);
  transition: border-color 0.2s ease, background 0.2s ease;
}

.led-item.green {
  --led-color: #5ea37c;
}

.led-item.blue {
  --led-color: #638ec2;
}

.led-item.is-on {
  border-color: var(--border-default);
  background: var(--bg-hover);
}

.led-main-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.led-identity {
  display: flex;
  align-items: center;
  gap: 11px;
}

/* 硬件级物理指示灯珠：小巧、克制、无整卡泛光 */
.led-lamp {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: #1b1e26;
  transition: background 0.22s ease, border-color 0.22s ease;
  flex: 0 0 auto;
}

.led-item.is-on .led-lamp {
  background: var(--led-color);
  border-color: var(--led-color);
}

.led-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.led-copy strong {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}

.led-copy span {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
}

.led-right {
  display: flex;
  align-items: center;
  gap: 12px;
}

.led-state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.led-state i {
  display: none;
}

.led-state.on {
  color: var(--text-primary);
}

/* 哑光精密拨动开关 */
.switch {
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
}

.switch:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.switch-track {
  position: relative;
  display: block;
  width: 42px;
  height: 24px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  background: #1a1d24;
  transition: background 0.22s ease, border-color 0.22s ease;
}

.switch-knob {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #c7ccd6;
  transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1), background 0.22s ease;
}

.switch.on .switch-track {
  border-color: var(--led-color);
  background: var(--led-color);
}

.switch.on .switch-knob {
  transform: translateX(18px);
  background: #f5f6f8;
}

/* ================================================================ 蜂鸣器 */
.buzzer-panel.is-ringing {
  border-color: rgba(198, 107, 107, 0.38);
}

.mode-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.mode-button {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 10px 11px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-inset);
  color: var(--text-secondary);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.18s ease, background 0.18s ease, color 0.18s ease;
}

.mode-button:hover:not(:disabled) {
  border-color: var(--border-default);
  background: var(--bg-hover);
  color: var(--text-primary);
}

.mode-button:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.mode-button.active {
  border-color: var(--border-strong);
  background: rgba(255, 255, 255, 0.1);
  color: var(--text-primary);
  box-shadow: var(--glass-shadow-sm);
}

.mode-index {
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
}

.mode-button strong {
  font-size: 13px;
  font-weight: 500;
  color: inherit;
}

.mode-button small {
  font-size: 11px;
  color: var(--text-muted);
}

.buzzer-live {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-inset);
}

.buzzer-live.ringing {
  border-color: rgba(198, 107, 107, 0.34);
  background: rgba(198, 107, 107, 0.08);
}

.buzzer-live-left {
  display: flex;
  align-items: center;
  gap: 10px;
}

.soundwave {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 18px;
}

.soundwave span {
  width: 2px;
  height: 5px;
  border-radius: 1px;
  background: rgba(255, 255, 255, 0.18);
}

.soundwave.active span {
  background: var(--accent-danger);
  animation: wave-bar 0.85s ease-in-out infinite;
}

.soundwave.active span:nth-child(1) { animation-delay: 0s; }
.soundwave.active span:nth-child(2) { animation-delay: 0.15s; }
.soundwave.active span:nth-child(3) { animation-delay: 0.3s; }
.soundwave.active span:nth-child(4) { animation-delay: 0.12s; }
.soundwave.active span:nth-child(5) { animation-delay: 0.24s; }

.live-label {
  display: block;
  font-size: 10px;
  color: var(--text-muted);
}

.buzzer-live strong {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
}

.buzzer-live strong.ringing {
  color: var(--accent-danger);
}

.buzzer-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-secondary);
}

.buzzer-pill i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--text-muted);
}

.buzzer-pill.active {
  color: var(--accent-danger);
}

.buzzer-pill.active i {
  background: var(--accent-danger);
}

/* ================================================================ 报警阈值 */
.threshold-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.threshold-group {
  margin: 0;
  padding: 12px 13px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-subtle);
  background: var(--bg-inset);
}

.threshold-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--text-primary);
}

.group-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-weight: 500;
}

.dot-temp,
.dot-humid {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.dot-temp {
  background: var(--accent-temp);
}

.dot-humid {
  background: var(--accent-humid);
}

.threshold-group-head em {
  font-style: normal;
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--text-muted);
}

/* 游标卡尺预览条 */
.mini-range-bar {
  position: relative;
  height: 3px;
  border-radius: 2px;
  background: rgba(255, 255, 255, 0.065);
  margin-bottom: 11px;
}

.mini-range-band {
  position: absolute;
  top: 0;
  bottom: 0;
  border-radius: 2px;
  transition: left 0.25s ease, width 0.25s ease;
}

.mini-range-bar.temp .mini-range-band {
  background: rgba(var(--accent-temp-rgb), 0.45);
}

.mini-range-bar.humid .mini-range-band {
  background: rgba(var(--accent-humid-rgb), 0.45);
}

.mini-range-pin {
  position: absolute;
  top: 50%;
  width: 2px;
  height: 9px;
  border-radius: 1px;
  background: var(--text-primary);
  transform: translate(-50%, -50%);
}

.threshold-inputs {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: end;
  gap: 8px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field > span:first-child {
  font-size: 11px;
  color: var(--text-muted);
}

.input-wrap {
  display: flex;
  align-items: center;
  height: 36px;
  padding: 0 10px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  background: rgba(6, 9, 15, 0.34);
  transition: border-color 0.18s ease, background 0.18s ease;
}

.input-wrap:focus-within {
  border-color: var(--border-strong);
  background: rgba(8, 12, 20, 0.5);
}

.input-wrap.invalid {
  border-color: var(--accent-danger);
  background: rgba(198, 107, 107, 0.06);
}

.input-wrap input {
  width: 100%;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.input-wrap input::-webkit-outer-spin-button,
.input-wrap input::-webkit-inner-spin-button {
  -webkit-appearance: none;
  margin: 0;
}

.input-wrap em {
  font-style: normal;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
  margin-left: 6px;
}

.range-dash {
  padding-bottom: 8px;
  color: var(--text-muted);
}

.field-error {
  margin: 6px 0 0;
  font-size: 11px;
  color: var(--accent-danger);
}

.threshold-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.btn-ghost,
.btn-primary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 34px;
  padding: 0 16px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.18s ease, border-color 0.18s ease, color 0.18s ease, transform 0.15s ease;
}

.btn-ghost:active:not(:disabled),
.btn-primary:active:not(:disabled) {
  transform: scale(0.97);
}

.btn-ghost {
  border: 1px solid var(--border-subtle);
  background: rgba(255, 255, 255, 0.04);
  box-shadow: var(--glass-shadow-sm);
  color: var(--text-secondary);
}

.btn-ghost.small {
  height: 30px;
  padding: 0 12px;
}

.btn-ghost:hover:not(:disabled) {
  border-color: var(--border-default);
  color: var(--text-primary);
  background: var(--bg-hover);
}

.btn-primary {
  border: 1px solid #d9dce2;
  background: #e6e8ec;
  color: #0e1014;
}

.btn-primary:hover:not(:disabled) {
  background: #f4f5f7;
}

.btn-ghost:disabled {
  cursor: not-allowed;
  opacity: 0.36;
}

.btn-primary:disabled {
  cursor: not-allowed;
  background: var(--bg-inset);
  border-color: var(--border-subtle);
  color: var(--text-muted);
}

/* 反馈提示 */
.action-note {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 0 0;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  background: var(--bg-inset);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.action-note.tone-sending,
.action-note.tone-waiting,
.action-note.tone-pending {
  border-color: rgba(121, 163, 184, 0.3);
  color: #a9c6d4;
}

.action-note.tone-success {
  border-color: rgba(107, 163, 134, 0.32);
  color: #9dc5b0;
}

.action-note.tone-error {
  border-color: rgba(198, 107, 107, 0.35);
  color: #dca1a1;
}

.mini-spinner {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  border: 1.5px solid rgba(255, 255, 255, 0.18);
  border-top-color: currentColor;
  animation: spin 0.8s linear infinite;
  flex: 0 0 auto;
}

.mini-spinner.dark {
  border-color: rgba(14, 16, 20, 0.2);
  border-top-color: #0e1014;
}

/* ================================================================ 页脚与轻提示 */
.app-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-top: 24px;
  padding-top: 14px;
  border-top: 1px solid var(--border-subtle);
  font-size: 11px;
  color: var(--text-muted);
}

.footer-code {
  font-family: var(--font-mono);
}

.toast-stack {
  position: fixed;
  right: 20px;
  bottom: 20px;
  z-index: 40;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-width: min(340px, calc(100vw - 28px));
  pointer-events: none;
}

.toast {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border-default);
  background: rgba(20, 23, 31, 0.82);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.12);
  font-size: 12px;
  color: var(--text-primary);
  overflow-wrap: anywhere;
  word-break: break-word;
}

.toast-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent-humid);
  flex: 0 0 auto;
}

.toast-success .toast-dot {
  background: var(--accent-ok);
}

.toast-warning .toast-dot {
  background: var(--accent-warn);
}

.toast-error .toast-dot {
  background: var(--accent-danger);
}

.toast-enter-active,
.toast-leave-active {
  transition: all 0.22s ease;
}

.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateY(8px);
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes wave-bar {
  0%,
  100% {
    height: 5px;
  }
  50% {
    height: 16px;
  }
}

/* ================================================================ 响应式 */
@media (max-width: 1140px) {
  .topbar {
    grid-template-columns: 1fr auto;
  }

  .top-status {
    grid-column: 1 / -1;
    justify-content: flex-start;
  }

  .layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 760px) {
  .app-shell {
    padding: 14px 14px 24px;
  }

  .topbar {
    grid-template-columns: 1fr;
    gap: 12px;
    padding-bottom: 14px;
  }

  .identity {
    justify-self: start;
    padding-left: 0;
    border-left: none;
  }

  .identity-copy {
    text-align: left;
  }

  .metrics-grid {
    grid-template-columns: 1fr;
  }

  .mock-banner {
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
  }

  .mock-code {
    display: none;
  }

  .panel {
    padding: 15px 15px;
  }

  .mode-grid {
    gap: 6px;
  }

  .mode-button {
    padding: 9px 8px;
  }

  .threshold-actions {
    flex-direction: column-reverse;
    align-items: stretch;
  }

  .toast-stack {
    right: 14px;
    left: 14px;
    bottom: 14px;
    max-width: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .soundwave.active span,
  .mini-spinner,
  .refresh-btn.spinning svg {
    animation: none !important;
  }
}
</style>
