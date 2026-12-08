<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

const canvasRef = ref(null)
let rafId = 0
let resizeHandler = null
let moveHandler = null
let leaveHandler = null
let visibilityHandler = null

onMounted(() => {
  const canvas = canvasRef.value
  if (!canvas) return
  const ctx = canvas.getContext('2d')
  if (!ctx) return

  const reduceMotion =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches

  let width = 0
  let height = 0
  let dpr = 1
  const pointer = { x: -9999, y: -9999, active: false }

  const PALETTE = [
    { r: 224, g: 232, b: 245 }, // 清冷星尘白
    { r: 224, g: 232, b: 245 },
    { r: 245, g: 187, b: 130 }, // 暖杏橙（呼应温度）
    { r: 158, g: 204, b: 226 }, // 雾石板蓝（呼应湿度）
  ]

  let orbs = []
  let motes = []

  function seed() {
    const area = width * height
    const moteCount = Math.max(42, Math.min(96, Math.round(area / 19000)))
    const orbCount = width < 760 ? 5 : 9

    orbs = Array.from({ length: orbCount }, (_, i) => {
      const tone = i % 3 === 0 ? PALETTE[2] : i % 3 === 1 ? PALETTE[3] : PALETTE[0]
      return {
        x: Math.random() * width,
        y: Math.random() * height,
        r: (width < 760 ? 52 : 72) + Math.random() * 88,
        vx: (Math.random() - 0.5) * 0.22,
        vy: (Math.random() - 0.5) * 0.18,
        tone,
        alpha: 0.065 + Math.random() * 0.06,
        phase: Math.random() * Math.PI * 2,
      }
    })

    motes = Array.from({ length: moteCount }, () => {
      const tone = PALETTE[Math.floor(Math.random() * PALETTE.length)]
      const depth = 0.4 + Math.random() * 0.85
      return {
        x: Math.random() * width,
        y: Math.random() * height,
        r: 0.8 + depth * 1.45,
        vx: (Math.random() - 0.5) * 0.24 * depth,
        vy: -(0.08 + Math.random() * 0.26) * depth,
        tone,
        baseAlpha: 0.18 + Math.random() * 0.48,
        phase: Math.random() * Math.PI * 2,
        twinkleSpeed: 0.008 + Math.random() * 0.016,
        swayAmp: 0.12 + Math.random() * 0.22,
      }
    })
  }

  function resize() {
    width = window.innerWidth
    height = window.innerHeight
    dpr = Math.min(window.devicePixelRatio || 1, 2)
    canvas.width = Math.floor(width * dpr)
    canvas.height = Math.floor(height * dpr)
    canvas.style.width = `${width}px`
    canvas.style.height = `${height}px`
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    if (!motes.length) seed()
  }

  function drawFrame(tick) {
    ctx.clearRect(0, 0, width, height)

    // 1. 景深柔焦光斑：掠过玻璃卡片背后时呈现真实透光与折射层次
    for (const orb of orbs) {
      if (!reduceMotion) {
        orb.x += orb.vx
        orb.y += orb.vy
        if (orb.x < -orb.r) orb.x = width + orb.r
        if (orb.x > width + orb.r) orb.x = -orb.r
        if (orb.y < -orb.r) orb.y = height + orb.r
        if (orb.y > height + orb.r) orb.y = -orb.r
      }
      const breath = 0.88 + 0.12 * Math.sin(tick * 0.0007 + orb.phase)
      const a = orb.alpha * breath
      const grad = ctx.createRadialGradient(orb.x, orb.y, 0, orb.x, orb.y, orb.r)
      grad.addColorStop(0, `rgba(${orb.tone.r}, ${orb.tone.g}, ${orb.tone.b}, ${a.toFixed(4)})`)
      grad.addColorStop(0.55, `rgba(${orb.tone.r}, ${orb.tone.g}, ${orb.tone.b}, ${(a * 0.32).toFixed(4)})`)
      grad.addColorStop(1, `rgba(${orb.tone.r}, ${orb.tone.g}, ${orb.tone.b}, 0)`)
      ctx.fillStyle = grad
      ctx.beginPath()
      ctx.arc(orb.x, orb.y, orb.r, 0, Math.PI * 2)
      ctx.fill()
    }

    // 2. 极轻连线（仅邻近粒子，克制低对比）
    const linkDist = 98
    const linkDistSq = linkDist * linkDist
    ctx.lineWidth = 0.65
    for (let i = 0; i < motes.length; i++) {
      const a = motes[i]
      for (let j = i + 1; j < motes.length; j++) {
        const b = motes[j]
        const dx = a.x - b.x
        const dy = a.y - b.y
        const d2 = dx * dx + dy * dy
        if (d2 < linkDistSq) {
          const ratio = 1 - Math.sqrt(d2) / linkDist
          ctx.strokeStyle = `rgba(210, 224, 242, ${(ratio * 0.095).toFixed(4)})`
          ctx.beginPath()
          ctx.moveTo(a.x, a.y)
          ctx.lineTo(b.x, b.y)
          ctx.stroke()
        }
      }
    }

    // 3. 悬浮微光粒子（带轻柔鼠标扰动）
    for (const m of motes) {
      if (!reduceMotion) {
        m.phase += m.twinkleSpeed
        m.x += m.vx + Math.sin(m.phase) * m.swayAmp * 0.35
        m.y += m.vy

        if (pointer.active) {
          const dx = m.x - pointer.x
          const dy = m.y - pointer.y
          const dist = Math.hypot(dx, dy)
          if (dist > 1 && dist < 130) {
            const push = ((130 - dist) / 130) * 0.45
            m.x += (dx / dist) * push
            m.y += (dy / dist) * push
          }
        }

        if (m.y < -12) {
          m.y = height + 12
          m.x = Math.random() * width
        }
        if (m.x < -12) m.x = width + 12
        if (m.x > width + 12) m.x = -12
      }

      const alpha = m.baseAlpha * (0.65 + 0.35 * Math.sin(m.phase))
      const glowR = m.r * 3.4
      const halo = ctx.createRadialGradient(m.x, m.y, 0, m.x, m.y, glowR)
      halo.addColorStop(0, `rgba(${m.tone.r}, ${m.tone.g}, ${m.tone.b}, ${alpha.toFixed(3)})`)
      halo.addColorStop(0.45, `rgba(${m.tone.r}, ${m.tone.g}, ${m.tone.b}, ${(alpha * 0.28).toFixed(3)})`)
      halo.addColorStop(1, `rgba(${m.tone.r}, ${m.tone.g}, ${m.tone.b}, 0)`)
      ctx.fillStyle = halo
      ctx.beginPath()
      ctx.arc(m.x, m.y, glowR, 0, Math.PI * 2)
      ctx.fill()

      ctx.fillStyle = `rgba(246, 249, 255, ${(alpha * 0.92).toFixed(3)})`
      ctx.beginPath()
      ctx.arc(m.x, m.y, m.r * 0.65, 0, Math.PI * 2)
      ctx.fill()
    }
  }

  function loop(tick) {
    if (!document.hidden) {
      drawFrame(tick)
    }
    rafId = window.requestAnimationFrame(loop)
  }

  resize()
  if (reduceMotion) {
    drawFrame(0)
  } else {
    rafId = window.requestAnimationFrame(loop)
  }

  resizeHandler = () => resize()
  moveHandler = (e) => {
    pointer.x = e.clientX
    pointer.y = e.clientY
    pointer.active = true
  }
  leaveHandler = () => {
    pointer.active = false
  }
  visibilityHandler = () => {
    if (!document.hidden && !reduceMotion && !rafId) {
      rafId = window.requestAnimationFrame(loop)
    }
  }

  window.addEventListener('resize', resizeHandler, { passive: true })
  window.addEventListener('pointermove', moveHandler, { passive: true })
  window.addEventListener('pointerleave', leaveHandler, { passive: true })
  document.addEventListener('visibilitychange', visibilityHandler)
})

onBeforeUnmount(() => {
  if (rafId) {
    window.cancelAnimationFrame(rafId)
    rafId = 0
  }
  if (resizeHandler) window.removeEventListener('resize', resizeHandler)
  if (moveHandler) window.removeEventListener('pointermove', moveHandler)
  if (leaveHandler) window.removeEventListener('pointerleave', leaveHandler)
  if (visibilityHandler) document.removeEventListener('visibilitychange', visibilityHandler)
})
</script>

<template>
  <canvas ref="canvasRef" class="particle-canvas" aria-hidden="true"></canvas>
</template>

<style scoped>
.particle-canvas {
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
}
</style>
