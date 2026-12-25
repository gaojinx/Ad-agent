<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import type { EChartsCoreOption } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
])

const props = withDefaults(
  defineProps<{ option: EChartsCoreOption; height?: string; mergeOnUpdate?: boolean }>(),
  {
    height: '280px',
    mergeOnUpdate: false,
  },
)

const emit = defineEmits<{
  (e: 'chart-click', params: Record<string, unknown>): void
}>()

const container = ref<HTMLElement | null>(null)
let chart: echarts.ECharts | null = null
let observer: ResizeObserver | null = null
let resizeTimer: number | undefined

onMounted(() => {
  if (!container.value) return
  chart = echarts.init(container.value)
  chart.setOption(props.option)
  chart.on('click', (params) => emit('chart-click', params as unknown as Record<string, unknown>))
  observer = new ResizeObserver(() => {
    // 防抖后再 resize；关闭动画，避免侧栏折叠后图表重绘再拖一帧
    window.clearTimeout(resizeTimer)
    resizeTimer = window.setTimeout(() => chart?.resize({ animation: { duration: 0 } }), 120)
  })
  observer.observe(container.value)
})

watch(
  () => props.option,
  (option) => {
    // merge 更新复用已有组件与坐标系，避免整图重建导致切换区间时明显卡顿
    if (props.mergeOnUpdate) {
      chart?.setOption(option, { notMerge: false, replaceMerge: ['series'] })
      return
    }
    chart?.setOption(option, true)
  },
  { deep: true },
)

onBeforeUnmount(() => {
  window.clearTimeout(resizeTimer)
  observer?.disconnect()
  observer = null
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div ref="container" class="echart" :style="{ height }" />
</template>

<style scoped>
.echart {
  width: 100%;
}
</style>
