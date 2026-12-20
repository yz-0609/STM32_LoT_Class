<script setup>
import { computed } from 'vue'

const props = defineProps({
  title: { type: String, required: true },
  value: { type: Number, default: null },
  unit: { type: String, default: '' },
  time: { type: Number, default: null },
  stale: { type: Boolean, default: false },
  hint: { type: String, default: '' },
  accent: { type: String, default: 'temp' },
  limits: { type: Array, default: () => [] },
})

const available = computed(() => typeof props.value === 'number' && Number.isFinite(props.value))
const display = computed(() => (available.value ? props.value.toFixed(1) : '—'))

const timeText = computed(() => {
  if (!props.time) return '等待设备上报'
  const date = new Date(props.time)
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  const ss = String(date.getSeconds()).padStart(2, '0')
  return `${props.stale ? '数据陈旧' : '更新于'} ${hh}:${mm}:${ss}`
})
const alarm = computed(() => available.value && !props.stale && props.limits.some(
  limit => limit.label === '下限' ? props.value < limit.value : props.value > limit.value
))
</script>

<template>
  <article class="metric-card" :class="{ alarm }">
    <div class="metric-label"><img :src="accent === 'temp' ? '/art/temp.svg' : '/art/water.svg'" alt="">{{ title }}<small v-if="alarm">超限</small></div>
    <div class="metric-number">{{ display }}<span>{{ unit }}</span></div>
    <div class="metric-hint">{{ hint }}</div>
    <small :class="{ warn: stale }">{{ timeText }}</small>
  </article>
</template>
