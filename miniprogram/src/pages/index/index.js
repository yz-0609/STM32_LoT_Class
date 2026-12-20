const { getOverview, getHistory, setLed, setBuzzer, setThresholds } = require('../../api.js')
const { drawTrend, prepareTrend, timeLabel } = require('./chart.js')

const METRICS = [
  { id: 'CurrentTemperature', name: '温度', unit: '°C', color: '#ba4d21', tone: 'warm' },
  { id: 'CurrentHumidity', name: '湿度', unit: '%RH', color: '#116248', tone: 'cool' },
]
const LEDS = [
  { id: 'led_1', name: '红灯', tone: 'red' },
  { id: 'led_2', name: '绿灯', tone: 'green' },
  { id: 'led_3', name: '蓝灯', tone: 'blue' },
]
const BUZZER_MODES = ['关闭', '强制开启', '自动报警']
const LIMITS = [
  { id: 'temp_min', name: '温度下限', unit: '°C', max: 50 },
  { id: 'temp_threshold', name: '温度上限', unit: '°C', max: 50 },
  { id: 'humidity_min', name: '湿度下限', unit: '%RH', max: 100 },
  { id: 'humidity_max', name: '湿度上限', unit: '%RH', max: 100 },
]

function stateLabel(value) {
  if (value === true) return '已开'
  if (value === false) return '已关'
  return '未知'
}

function currentScene() {
  const hour = new Date().getHours()
  if (hour < 5 || hour >= 19) return 'night'
  if (hour < 9) return 'dawn'
  return hour < 17 ? 'daylight' : 'sunset'
}

function formatMetric(metric, sample, now, staleAfter, limits = {}) {
  const temp = metric.tone === 'warm'
  const low = temp ? limits.temp_min : limits.humidity_min
  const high = temp ? limits.temp_threshold : limits.humidity_max
  const hasRange = low != null && high != null
  const time = sample && sample.time
  return {
    ...metric,
    range: hasRange ? low + '–' + high + ' ' + metric.unit : '—',
    alarm: Boolean(hasRange && sample && sample.available && (sample.value < low || sample.value > high)),
    value: sample && sample.available ? Number(sample.value).toFixed(1) : '—',
    time: time ? timeLabel(time, true) : '暂无采样',
    stale: Boolean(time && now - time > staleAfter * 1000),
  }
}

function makeDraft(values = {}) {
  const draft = {}
  for (const { id } of LIMITS) {
    draft[id] = values[id] == null ? '' : String(values[id])
  }
  return draft
}

function readLimits(draft) {
  const values = {}
  for (const { id, name, max } of LIMITS) {
    const input = draft[id].trim()
    const number = Number(input)
    if (!/^\d+(\.\d)?$/.test(input) || number > max) {
      throw new Error(`${name}请输入 0–${max} 之间的数值，最多一位小数。`)
    }
    values[id] = number
  }
  if (values.temp_min > values.temp_threshold || values.humidity_min > values.humidity_max) {
    throw new Error('温度或湿度下限不能高于对应的上限。')
  }
  return values
}

Page({
  data: {
    scene: currentScene(),
    deviceName: '',
    status: '正在连接',
    statusTone: 'idle',
    mock: false,
    reportedTime: '',
    metrics: METRICS.map((metric) => formatMetric(metric)),
    metricIndex: 0,
    ranges: [15, 30, 60],
    minutes: 30,
    historyLoading: true,
    historyError: '',
    pointCount: 0,
    smooth: true,
    stats: [],
    inspected: '',
    statNames: ['最低', '平均', '最高'],
    leds: LEDS.map((led) => ({ ...led, value: null, label: '未知' })),
    buzzerMode: null,
    buzzerModes: BUZZER_MODES,
    buzzerState: '状态未知',
    limitRows: [
      { name: '温度', icon: 'temp', fields: LIMITS.slice(0, 2) },
      { name: '湿度', icon: 'water', fields: LIMITS.slice(2) },
    ],
    draft: makeDraft(),
    editing: false,
    canControl: false,
    busy: false,
    feedback: '',
    feedbackError: false,
    error: '',
  },

  onShow() {
    this.visible = true
    this.setData({ scene: currentScene() })
    this.refresh()
    this.loadHistory()
    this.timer = setInterval(() => {
      const scene = currentScene()
      if (scene !== this.data.scene) this.setData({ scene })
      if (!this.data.busy && !this.readPending) this.refresh()
    }, 5000)
  },

  onResize() {
    this.initCanvas()
  },

  sceneError(event) {
    console.warn('山景加载失败', this.data.scene, event.detail.errMsg)
  },

  onReady() {
    this.initCanvas()
  },

  initCanvas() {
    wx.createSelectorQuery().select('#trend').fields({ node: true, size: true, rect: true }).exec(([canvas]) => {
      if (!canvas || !canvas.node || !canvas.width || !canvas.height) return
      const { node, width, height } = canvas
      const dpr = wx.getWindowInfo().pixelRatio
      node.width = Math.round(width * dpr)
      node.height = Math.round(height * dpr)
      const ctx = node.getContext('2d')
      ctx.scale(dpr, dpr)
      this.canvas = { ctx, width, height, left: canvas.left }
      this.renderTrend()
    })
  },

  onHide() {
    this.visible = false
    this.cursor = null
    clearTimeout(this.cursorTimer)
    clearTimeout(this.feedbackTimer)
    clearInterval(this.timer)
  },

  onUnload() {
    this.onHide()
    this.canvas = null
  },

  async onPullDownRefresh() {
    try {
      await Promise.all([this.data.busy ? null : this.refresh(), this.loadHistory()])
    } finally {
      wx.stopPullDownRefresh()
    }
  },

  async refresh() {
    if (this.readPending) return this.readPending
    this.readPending = this.readOverview()
    try {
      return await this.readPending
    } finally {
      this.readPending = null
    }
  },

  async readOverview() {
    try {
      const overview = await getOverview()
      if (!this.visible) return
      const { device, controls, sensors } = overview
      this.controls = controls
      this.latestSensors = sensors
      this.clockOffset = overview.server_time - Date.now()
      this.setData({
        deviceName: overview.device_name,
        mock: overview.mock,
        status: { live: '近期有上报', stale: '上报已过期', no_data: '暂无设备数据' }[device.status] || '状态未知',
        statusTone: device.status === 'live' ? 'live' : 'idle',
        reportedTime: device.last_report_time ? timeLabel(device.last_report_time, true) : '',
        metrics: METRICS.map((metric) => formatMetric(metric, sensors[metric.id], overview.server_time, device.stale_after_seconds, controls.thresholds)),
        leds: LEDS.map((led) => ({ ...led, value: controls.leds[led.id], label: stateLabel(controls.leds[led.id]) })),
        buzzerMode: controls.buzzer_mode,
        buzzerState: controls.buzzer_active === null ? '状态未知' : controls.buzzer_active ? '正在鸣响' : '静音',
        canControl: device.status === 'live',
        draft: this.data.editing ? this.data.draft : makeDraft(controls.thresholds),
        error: '',
      })
      this.appendLatest()
      this.renderTrend()
      return controls
    } catch (error) {
      if (this.visible) this.setData({ error: error.message, canControl: false, status: '连接失败', statusTone: 'idle' })
    }
  },

  async loadHistory() {
    const revision = (this.historyRevision || 0) + 1
    this.historyRevision = revision
    this.cursor = null
    this.history = null
    this.setData({ historyLoading: true, historyError: '', pointCount: 0 })
    this.renderTrend()
    try {
      const result = await getHistory(this.data.minutes)
      if (!this.visible || revision !== this.historyRevision) return
      this.history = result.series
      this.clockOffset = result.end_time - Date.now()
      this.setData({ historyLoading: false })
      this.appendLatest()
      this.renderTrend()
    } catch (error) {
      if (!this.visible || revision !== this.historyRevision) return
      this.setData({ historyError: error.message, historyLoading: false })
    }
  },

  appendLatest() {
    if (!this.history || !this.latestSensors) return
    const cutOff = Date.now() + (this.clockOffset || 0) - this.data.minutes * 60000
    for (const { id } of METRICS) {
      const history = this.history[id].filter((point) => point.time >= cutOff)
      const { available, value, time } = this.latestSensors[id]
      const latest = history[history.length - 1]
      if (available && time >= cutOff && (!latest || time > latest.time)) history.push({ time, value })
      this.history[id] = history
    }
  },

  renderTrend() {
    const metric = METRICS[this.data.metricIndex]
    const end = Date.now() + (this.clockOffset || 0)
    const start = end - this.data.minutes * 60000
    const samples = this.history ? this.history[metric.id] : []
    this.trend = prepareTrend(samples, start, end, this.data.smooth)
    this.setData({
      pointCount: this.trend ? this.trend.count : 0,
      stats: this.trend ? this.trend.stats : [],
    })
    this.paintTrend()
  },

  paintTrend() {
    if (!this.canvas) return
    const { ctx, width, height } = this.canvas
    const metric = METRICS[this.data.metricIndex]
    const inspected = drawTrend(ctx, width, height, this.trend, metric.color, this.cursor, metric.unit) || ''
    if (inspected !== this.data.inspected) this.setData({ inspected })
  },

  selectLine(event) {
    this.cursor = null
    this.setData({ smooth: event.currentTarget.dataset.mode === 'smooth' })
    this.renderTrend()
  },

  inspectTrend(event) {
    const touch = event.touches[0]
    if (!touch || !this.canvas || !this.trend) return
    clearTimeout(this.cursorTimer)
    this.cursor = typeof touch.x === 'number' ? touch.x : touch.clientX - this.canvas.left
    this.paintTrend()
  },

  releaseTrend() {
    clearTimeout(this.cursorTimer)
    this.cursorTimer = setTimeout(() => this.clearTrend(), 2500)
  },

  clearTrend() {
    this.cursor = null
    this.paintTrend()
  },

  selectMetric(event) {
    this.cursor = null
    this.setData({ metricIndex: Number(event.currentTarget.dataset.index) })
    this.renderTrend()
  },

  selectRange(event) {
    const minutes = Number(event.currentTarget.dataset.minutes)
    if (minutes === this.data.minutes) return
    this.setData({ minutes })
    return this.loadHistory()
  },

  toggleLed(event) {
    const { id } = event.currentTarget.dataset
    const led = this.data.leds.find((item) => item.id === id)
    if (!led || typeof led.value !== 'boolean') return
    const target = !led.value
    return this.runCommand(led.name, () => setLed(id, target), (controls) => controls.leds[id] === target, null, id)
  },

  changeBuzzer(event) {
    const mode = Number(event.currentTarget.dataset.mode)
    if (mode === this.data.buzzerMode) return
    return this.runCommand('蜂鸣器', () => setBuzzer(mode), (controls) => controls.buzzer_mode === mode)
  },

  editLimit(event) {
    const { id } = event.currentTarget.dataset
    this.setData({ [`draft.${id}`]: event.detail.value, editing: true })
  },

  resetLimits() {
    const thresholds = this.controls && this.controls.thresholds
    this.setData({ draft: makeDraft(thresholds), editing: false })
  },

  saveLimits() {
    clearTimeout(this.feedbackTimer)
    let values
    try {
      values = readLimits(this.data.draft)
    } catch (error) {
      this.setData({ feedback: error.message, feedbackError: true })
      return
    }
    return this.runCommand('报警阈值', () => setThresholds(values), (controls) => (
      LIMITS.every(({ id }) => controls.thresholds[id] != null && Math.abs(controls.thresholds[id] - values[id]) < 0.05)
    ), () => this.resetLimits())
  },

  async runCommand(label, send, matches, onConfirmed, ledId) {
    if (!this.data.canControl || this.data.busy) return
    clearTimeout(this.feedbackTimer)
    this.setData({ busy: true, feedback: `${label}正在等待设备回执…`, feedbackError: false })
    try {
      if (this.readPending) await this.readPending
      const result = await send()
      if (!this.visible) return
      this.setData({ feedback: `${label}已回执，正在核对属性回报…` })
      // Only use values verified by the backend, never the requested target itself.
      const report = result.report
      if (ledId && report && report.confirmed && report.values && typeof report.values[ledId] === 'boolean') {
        const leds = { ...this.controls.leds, [ledId]: report.values[ledId] }
        if (matches({ leds })) {
          this.controls.leds = leds
          this.setData({
            leds: LEDS.map(led => ({ ...led, value: leds[led.id], label: stateLabel(leds[led.id]) })),
            feedback: label + '状态已确认。',
          })
          return
        }
      }
      const deadline = Date.now() + (result.timeout_seconds || 10) * 1000
      do {
        const controls = await this.refresh()
        if (!this.visible) return
        if (controls && matches(controls)) {
          if (onConfirmed) onConfirmed()
          this.setData({ feedback: `${label}状态已确认。` })
          return
        }
        if (Date.now() >= deadline) break
        await new Promise((resolve) => setTimeout(resolve, 1000))
      } while (this.visible)
      if (this.visible) this.setData({ feedback: `${label}已回执，尚未读到目标状态，请刷新核对。`, feedbackError: true })
    } catch (error) {
      if (this.visible) this.setData({ feedback: error.message, feedbackError: true })
    } finally {
      this.setData({ busy: false, ...(this.visible ? {} : { feedback: '' }) })
      if (this.visible && !this.data.feedbackError) {
        this.feedbackTimer = setTimeout(() => this.setData({ feedback: '' }), 3500)
      }
    }
  },
})
