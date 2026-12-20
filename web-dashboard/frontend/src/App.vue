<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { api, ApiError } from './api'
import HistoryChart from './components/HistoryChart.vue'
import MetricCard from './components/MetricCard.vue'

const LEDS = [
  { id: 'led_1', label: '红灯', code: 'led_1', tone: 'red' },
  { id: 'led_2', label: '绿灯', code: 'led_2', tone: 'green' },
  { id: 'led_3', label: '蓝灯', code: 'led_3', tone: 'blue' },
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
let pollTimer = null
let clockTimer = null
let waitTimer = null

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

function formatThreshold(value) {
  const parsed = toNumber(value)
  return parsed === null ? '—' : parsed.toFixed(1)
}

function notify(message, tone = 'info') {
  const id = ++toastSequence
  toasts.value.push({ id, message, tone })
  window.setTimeout(() => {
    toasts.value = toasts.value.filter((toast) => toast.id !== id)
  }, 4600)
}

/* ---------------------------------------------------------------- 头部状态 */
const scene = computed(() => {
  const hour = new Date(nowTick.value).getHours()
  if (hour < 5 || hour >= 19) return 'night'
  if (hour < 9) return 'dawn'
  return hour < 17 ? 'daylight' : 'sunset'
})
const isMock = computed(() => Boolean(overview.value?.mock ?? health.value?.mock))
const isReal = computed(() => backendChecked.value && !isMock.value)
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
const lastReportAgo = computed(() => {
  if (dataAge.value === null) return '暂无上报'
  if (dataAge.value < 2) return '刚刚'
  if (dataAge.value < 60) return `${Math.round(dataAge.value)} 秒前`
  if (dataAge.value < 3600) return `${Math.floor(dataAge.value / 60)} 分钟前`
  return `${(dataAge.value / 3600).toFixed(1)} 小时前`
})
const dataStale = computed(() => ['stale', 'offline'].includes(dataStatus.value.key))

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

const tempRangeHint = computed(() => {
  const min = toNumber(thresholds.value.temp_min)
  const max = toNumber(thresholds.value.temp_threshold)
  if (min === null || max === null) return '参考范围等待设备回报'
  return `参考范围 ${min} – ${max} °C`
})
const humidityRangeHint = computed(() => {
  const min = toNumber(thresholds.value.humidity_min)
  const max = toNumber(thresholds.value.humidity_max)
  if (min === null || max === null) return '参考范围等待设备回报'
  return `参考范围 ${min} – ${max} %RH`
})

/* ---------------------------------------------------------------- 历史曲线 */
const noLimits = []
const showLimits = ref(false)
const historyMinutes = ref(30)
const historyOptions = [15, 30, 60]
const temperatureHistory = ref([])
const humidityHistory = ref([])
const historyLoading = ref(true)
const historyError = ref('')
const historyEnd = ref(Date.now())
const smoothHistory = ref(true)
let historyRequest = 0

const tempThresholds = computed(() => {
  const list = []
  const min = toNumber(thresholds.value.temp_min)
  const max = toNumber(thresholds.value.temp_threshold)
  if (min !== null) list.push({ label: '下限', value: min, color: '#766e60' })
  if (max !== null) list.push({ label: '上限', value: max, color: '#ba4d21' })
  return list
})
const humidityThresholds = computed(() => {
  const list = []
  const min = toNumber(thresholds.value.humidity_min)
  const max = toNumber(thresholds.value.humidity_max)
  if (min !== null) list.push({ label: '下限', value: min, color: '#766e60' })
  if (max !== null) list.push({ label: '上限', value: max, color: '#116248' })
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

async function loadHistory() {
  const requestId = ++historyRequest
  historyLoading.value = true
  historyError.value = ''
  try {
    const data = await api.history(historyMinutes.value)
    if (requestId !== historyRequest) return
    temperatureHistory.value = normalizeSeries(data.series?.CurrentTemperature)
    humidityHistory.value = normalizeSeries(data.series?.CurrentHumidity)
    historyEnd.value = data.end_time
    if (overview.value) appendLiveReadings(overview.value)
  } catch (error) {
    if (requestId !== historyRequest) return
    historyError.value = error.message
  } finally {
    if (requestId === historyRequest) historyLoading.value = false
  }
}

function changeHistoryRange(minutes) {
  if (minutes === historyMinutes.value) return
  historyMinutes.value = minutes
  loadHistory()
}

function appendLivePoint(targetRef, time, value) {
  const timestamp = Number(time)
  const numeric = Number(value)
  if (!Number.isFinite(timestamp) || !Number.isFinite(numeric)) return
  const points = targetRef.value
  if (!points.length) {
    targetRef.value = [{ time: timestamp, value: numeric }]
    return
  }
  const last = points[points.length - 1]
  if (timestamp === last.time) {
    points[points.length - 1] = { time: timestamp, value: numeric }
    targetRef.value = [...points]
    return
  }
  if (timestamp < last.time) {
    if (points.some((point) => point.time === timestamp)) return
    targetRef.value = [...points, { time: timestamp, value: numeric }].sort(
      (a, b) => a.time - b.time,
    )
    return
  }
  points.push({ time: timestamp, value: numeric })
  if (points.length > 1800) points.splice(0, points.length - 1800)
  targetRef.value = [...points]
}

function appendLiveReadings(data) {
  historyEnd.value = Math.max(historyEnd.value, data.server_time || 0)
  const start = historyEnd.value - historyMinutes.value * 60000
  const temperature = data?.sensors?.CurrentTemperature
  const humidity = data?.sensors?.CurrentHumidity
  if (temperature?.available && temperature.time) {
    appendLivePoint(temperatureHistory, temperature.time, temperature.value)
  }
  if (humidity?.available && humidity.time) {
    appendLivePoint(humidityHistory, humidity.time, humidity.value)
  }
  for (const source of [temperatureHistory, humidityHistory]) {
    if (source.value.length && source.value[0].time < start) source.value = source.value.filter(p => p.time >= start)
  }
}

function applyReportedValues(values) {
  if (!values || !overview.value?.controls) return
  for (const [identifier, value] of Object.entries(values)) {
    if (identifier in overview.value.controls.leds) {
      overview.value.controls.leds[identifier] = value
    } else if (identifier === 'buzzer_mode' || identifier === 'buzzer_active') {
      overview.value.controls[identifier] = value
    } else if (identifier in overview.value.controls.thresholds) {
      overview.value.controls.thresholds[identifier] = value
    }
  }
}

/* ---------------------------------------------------------------- 数据轮询 */
async function refreshOverview({ silent = false } = {}) {
  if (refreshing.value) return
  refreshing.value = true
  try {
    const data = await api.overview()
    overview.value = data
    backendOnline.value = true
    backendChecked.value = true
    globalError.value = ''
    lastOverviewAt.value = Date.now()
    appendLiveReadings(data)
    syncThresholdForm(data.controls)
    checkPending()
  } catch (error) {
    backendOnline.value = false
    backendChecked.value = true
    globalError.value = error.message
    if (!silent) notify(error.message, 'error')
  } finally {
    refreshing.value = false
    loading.value = false
  }
}

async function loadHealth() {
  try {
    health.value = await api.health()
    backendOnline.value = true
  } catch (error) {
    backendOnline.value = false
    globalError.value = error.message
  } finally {
    backendChecked.value = true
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
  ui.timer = window.setTimeout(() => {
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
    if (now >= ui.deadline && !refreshing.value) {
      ui.phase = 'error'
      ui.deadline = 0
      const last = reported === null ? '未知' : reported ? '开启' : '关闭'
      ui.message = `设备已回执，属性同步超时。上次读回为${last}`
      notify(`${led.label}已回执，尚未读到目标状态。`, 'warning')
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
  buzzerUi.timer = window.setTimeout(() => {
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
  if (waitTimer) return
  waitTimer = window.setInterval(waitTick, 1200)
  waitTick()
}

async function waitTick() {
  if (refreshing.value) return
  const now = Date.now()
  const finalRead = LEDS.some(({ id }) => ledUi[id].phase === 'waiting' && now >= ledUi[id].deadline)
  if (hasPending() && (finalRead || now - lastOverviewAt.value > 1400)) {
    await refreshOverview({ silent: true })
  }
  checkPending()
  if (!hasPending()) stopWaitTimer()
}

/* --------------------------------------------------------------- 生命周期 */
function onVisibilityChange() {
  if (!document.hidden) {
    refreshOverview({ silent: true })
  }
}

onMounted(async () => {
  await loadHealth()
  await Promise.all([refreshOverview(), loadHistory()])
  pollTimer = window.setInterval(() => refreshOverview({ silent: true }), 5000)
  clockTimer = window.setInterval(() => {
    nowTick.value = Date.now()
  }, 1000)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onBeforeUnmount(() => {
  if (pollTimer) window.clearInterval(pollTimer)
  if (clockTimer) window.clearInterval(clockTimer)
  stopWaitTimer()
  for (const led of LEDS) {
    if (ledUi[led.id].timer) window.clearTimeout(ledUi[led.id].timer)
  }
  clearBuzzerTimer()
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <h1><img src="/favicon.svg" alt="">云岚 <span>室内环境监控</span></h1>
      <div class="top-status">
        <span class="status-chip" :class="backendOnline ? 'is-ok' : backendChecked ? 'is-bad' : 'is-idle'">
          <i aria-hidden="true"></i>{{ backendOnline ? '后端已连接' : backendChecked ? '后端未连接' : '正在连接' }}
        </span>
        <span class="status-chip" :class="statusClass" :title="`最后上报：${formatFullTime(lastReportTime)}`">
          <i aria-hidden="true"></i>{{ dataStatus.label }}
        </span>
        <span class="time-chip">
          <span>最后上报</span>
          <strong>{{ formatTime(lastReportTime) }}</strong>
          <small>{{ lastReportAgo }}</small>
        </span>
      </div>

      <span :title="productId">{{ deviceName }}</span>
      <button class="refresh" :disabled="refreshing" @click="manualRefresh" aria-label="刷新数据"><img src="/art/refresh.svg" alt=""></button>
    </header>

    <div v-if="isMock" class="mock-banner" data-testid="mock-banner">
      <span class="mock-flag"><i aria-hidden="true"></i>模拟数据 · MOCK</span>
      <p>当前为本地模拟模式：温湿度、回执与设备状态均由模拟器生成，不会访问 OneNET，也不会控制真实开发板。</p>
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

    <main>
        <div class="metrics-grid" :class="{ stale: dataStale }">
          <img class="mountains" :src="'/art/' + scene + '.webp'" alt="">
          <MetricCard
            title="温度"
            accent="temp"
            :value="temperatureValue"
            unit="°C"
            :time="temperatureSensor?.time"
            :stale="dataStale && temperatureValue !== null"
            :hint="tempRangeHint"
            :limits="tempThresholds"
          />
          <MetricCard
            title="湿度"
            accent="humidity"
            :value="humidityValue"
            unit="%RH"
            :time="humiditySensor?.time"
            :stale="dataStale && humidityValue !== null"
            :hint="humidityRangeHint"
            :limits="humidityThresholds"
          />
        </div>

      <div class="layout">
      <section class="left-column" aria-label="历史曲线">
        <div v-if="historyError" class="inline-error" role="alert">
          <span>历史曲线读取失败：{{ historyError }}</span>
          <button type="button" class="text-button" @click="loadHistory">重试</button>
        </div>

        <div class="range-row">
          <span class="range-label"><img src="/art/trend.svg" alt="">历史趋势</span>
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

        <article class="panel chart-panel">
          <HistoryChart
            title="温度趋势"
            unit="°C"
            color="#ba4d21"
            :data="temperatureHistory"
            :thresholds="showLimits ? tempThresholds : noLimits"
            :loading="historyLoading"
            :end="historyEnd"
            :minutes="historyMinutes"
            :smooth="smoothHistory"
          />
        </article>

        <article class="panel chart-panel">
          <HistoryChart
            title="湿度趋势"
            unit="%RH"
            color="#116248"
            :data="humidityHistory"
            :thresholds="showLimits ? humidityThresholds : noLimits"
            :loading="historyLoading"
            :end="historyEnd"
            :minutes="historyMinutes"
            :smooth="smoothHistory"
          />
        </article>
        <div class="chart-options">
          <label class="show-limits"><input type="checkbox" v-model="showLimits">显示阈值线</label>
          <label class="show-limits"><input type="checkbox" v-model="smoothHistory">加权平滑</label>
        </div>
      </section>

      <aside class="right-column" aria-label="设备状态与控制">
        <section class="panel control-panel">
          <h2><img src="/art/bulb.svg" alt="">板载指示灯</h2>
          <div class="led-list">
            <div v-for="led in LEDS" :key="led.id" class="led-item" :class="led.tone">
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
                <img :src="'/art/' + (ledReported(led.id) ? 'lit-' : 'bulb-') + led.tone + '.svg'" alt="">
                <span>{{ led.label }}<small>{{ ledReported(led.id) === null ? '未知' : ledReported(led.id) ? '已开' : '已关' }}</small></span>
              </button>
              <p v-if="ledUi[led.id].message" class="action-note" :class="`tone-${ledUi[led.id].phase}`">
                <span v-if="['sending', 'waiting'].includes(ledUi[led.id].phase)" class="mini-spinner" aria-hidden="true"></span>
                {{ ledUi[led.id].message }}
              </p>
            </div>
          </div>
        </section>

        <section class="panel buzzer-panel">
          <h2><img src="/art/sound.svg" alt="">蜂鸣器
            <small class="buzzer-live" :class="{ ringing: buzzerActive }">{{ buzzerModeLabel }} · {{ buzzerActive === null ? '等待回报' : buzzerActive ? '正在鸣响' : '静音' }}</small>
          </h2>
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
              <span :title="mode.desc">{{ mode.label }}</span>
            </button>
          </div>

          <p v-if="buzzerUi.message" class="action-note" :class="`tone-${buzzerUi.phase}`">
            <span v-if="['sending', 'waiting'].includes(buzzerUi.phase)" class="mini-spinner" aria-hidden="true"></span>
            {{ buzzerUi.message }}
          </p>
        </section>

        <section class="panel threshold-panel">
          <h2><img src="/art/bell.svg" alt="">报警阈值</h2>
          <form class="threshold-form" novalidate @submit.prevent="saveThresholds">
            <div class="limits">
              <div class="limit-row"><span></span><span>下限</span><span>上限</span></div>
              <div v-for="(fields, idx) in [['temp_min','temp_threshold'],['humidity_min','humidity_max']]" :key="idx" class="limit-row">
                <span><img :src="idx ? '/art/water.svg' : '/art/temp.svg'" alt="">{{ idx ? '湿度' : '温度' }}</span>
                <label v-for="field in fields" :key="field" class="input-wrap" :class="{ invalid: thresholdErrors[field] }">
                  <input v-model="thresholdForm[field]" type="number" inputmode="decimal"
                    :min="THRESHOLD_META[field].min" :max="THRESHOLD_META[field].max" step="0.1"
                    :aria-label="THRESHOLD_META[field].label.replace('度','度报警')"
                    :aria-invalid="Boolean(thresholdErrors[field])" :disabled="thresholdLocked"
                    @input="markThresholdDirty(field)">
                  <em>{{ idx ? '%' : '°C' }}</em>
                </label>
              </div>
            </div>
            <p v-for="field in THRESHOLD_FIELDS.filter(key => thresholdErrors[key])" :key="field" class="field-error">{{ thresholdErrors[field] }}</p>
            <p v-if="thresholdFeedback.text" class="action-note threshold-feedback" :class="`tone-${thresholdFeedback.tone}`">
              <span v-if="['pending'].includes(thresholdFeedback.tone)" class="mini-spinner" aria-hidden="true"></span>
              {{ thresholdFeedback.text }}
            </p>

            <div class="threshold-actions">
              <button
                type="button"
                class="btn-ghost"
                :disabled="thresholdLocked"
                v-if="thresholdDirty"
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
          </form>
        </section>
      </aside>
      </div>
      <details>
        <summary>数据链路 · {{ productId }} · 按设备上报时间 · 单页 ≤ 100 条</summary>
        <div class="link-row">
            <span class="link-tag up">UP</span>
            <p>DHT11 → STM32 → OneNET</p>
            <em>约 5 秒</em>
          </div>
          <div class="link-row">
            <span class="link-tag down">DOWN</span>
            <p>浏览器 → 后端 → OneNET → STM32</p>
            <em>属性设置</em>
          </div>
          <div class="link-meta">
            <span>最后上报 {{ formatFullTime(lastReportTime) }}</span>
            <span>{{ lastReportAgo }}</span>
          </div>
          <p class="link-note">OneNET 未提供简化的实时在线标记，本页以最后上报时间判断数据是否陈旧（阈值 {{ staleAfter }} 秒）。</p>

      </details>
    </main>

    <footer class="app-footer">
      <span>数据源：{{ overview?.source_label || (isMock ? '模拟数据' : 'OneNET 物模型') }} · 轮询 5 秒 · 历史分页 ≤ 100 条/页</span>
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
