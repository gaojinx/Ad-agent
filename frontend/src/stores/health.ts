import { computed, ref } from 'vue'

import { defineStore } from 'pinia'

import { getHealth } from '@/api'
import type { HealthResponse } from '@/api/types'

/**
 * 全局健康状态：头部指示灯、模板模式横幅、视觉模型前置提示共用一份数据，
 * 避免各组件各自轮询 /health。
 */
export const useHealthStore = defineStore('health', () => {
  const health = ref<HealthResponse | null>(null)
  const error = ref(false)
  const loaded = ref(false)

  async function load(): Promise<void> {
    try {
      health.value = await getHealth()
      error.value = false
    } catch {
      error.value = true
    } finally {
      loaded.value = true
    }
  }

  /** 未配置 LLM Key：问数会静默降级为 5 类模板，界面上必须明示 */
  const llmReady = computed(() => health.value?.llm ?? true)
  const dbReady = computed(() => health.value?.db ?? true)
  const degraded = computed(() => health.value?.status === 'degraded')
  /** 视觉模型未配置时图片解析不可用，上传前就要提示 */
  const visionReady = computed(() => health.value?.vision ?? true)
  /** 视频读取模型未配置时视频解析不可用，上传前就要提示 */
  const videoReady = computed(() => health.value?.video ?? true)

  return {
    health,
    error,
    loaded,
    llmReady,
    dbReady,
    degraded,
    visionReady,
    videoReady,
    load,
  }
})
