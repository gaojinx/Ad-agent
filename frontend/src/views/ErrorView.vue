<script setup lang="ts">
import { computed } from 'vue'

import { useRoute, useRouter } from 'vue-router'

import BrandMark from '@/components/common/BrandMark.vue'
import { usePreferencesStore } from '@/stores/preferences'
import { landingPath } from '@/utils/landing'

const props = withDefaults(
  defineProps<{
    code?: string
    title?: string
    description?: string
  }>(),
  {
    code: '404',
    title: '页面不存在',
    description: '这个地址可能已失效、被移动，或者链接输入有误。',
  },
)

const route = useRoute()
const router = useRouter()
const preferences = usePreferencesStore()

const isForbidden = computed(() => props.code === '403')
const fromPath = computed(() => {
  const value = route.query.from
  return typeof value === 'string' && value.startsWith('/') ? value : ''
})
const needRole = computed(() => {
  const value = route.query.need
  if (value === 'super_admin') return '该页面仅超级管理员可访问'
  if (value === 'admin') return '该页面仅管理员及以上可访问'
  return ''
})
const finalDescription = computed(() => {
  if (isForbidden.value) return needRole.value || props.description || '当前账号没有访问该页面的权限。'
  return props.description
})

function goHome(): void {
  void router.replace(landingPath(preferences.prefs.default_page))
}

function goBack(): void {
  if (window.history.length > 1) router.back()
  else goHome()
}
</script>

<template>
  <main class="error-page">
    <div class="error-brand" aria-hidden="true">
      <BrandMark :size="24" decorative />
      <span>Ad Agent</span>
    </div>

    <section class="error-card" role="alert" aria-labelledby="error-title">
      <p class="error-code" :class="{ forbidden: isForbidden }">{{ code }}</p>
      <h1 id="error-title" class="error-title">{{ title }}</h1>
      <p class="error-desc">{{ finalDescription }}</p>
      <p v-if="isForbidden && fromPath" class="error-from">
        尝试访问：<code>{{ fromPath }}</code>
      </p>
      <p v-if="isForbidden" class="error-hint">
        如需访问，请联系超级管理员调整账号角色，或返回工作台继续使用其它功能。
      </p>
      <div class="error-actions">
        <el-button type="primary" @click="goHome">返回工作台</el-button>
        <el-button @click="goBack">返回上一页</el-button>
      </div>
    </section>
  </main>
</template>

<style scoped>
.error-page {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  min-height: 100dvh;
  padding: 24px;
  background:
    radial-gradient(circle at 20% 15%, color-mix(in srgb, var(--brand) 10%, transparent), transparent 42%),
    radial-gradient(circle at 82% 85%, color-mix(in srgb, var(--brand) 7%, transparent), transparent 40%),
    var(--app-bg);
  color: var(--text);
}

.error-brand {
  position: absolute;
  top: 24px;
  left: 28px;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
}


.error-card {
  width: min(460px, 100%);
  padding: 36px 32px 30px;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: color-mix(in srgb, var(--panel) 92%, transparent);
  box-shadow: 0 18px 50px rgba(0, 0, 0, 0.12);
  text-align: center;
}

.error-code {
  margin: 0 0 4px;
  color: var(--brand);
  font-size: 56px;
  font-weight: 750;
  line-height: 1;
  letter-spacing: -2px;
  font-variant-numeric: tabular-nums;
}

.error-code.forbidden {
  color: var(--warning);
}

.error-title {
  margin: 10px 0 8px;
  font-size: 20px;
  font-weight: 650;
  letter-spacing: -0.2px;
}

.error-desc {
  margin: 0 auto;
  max-width: 360px;
  color: var(--muted);
  font-size: 13.5px;
  line-height: 1.7;
}

.error-from {
  margin: 12px 0 0;
  padding: 6px 10px;
  border-radius: 7px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.error-from code {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: var(--text);
}

.error-hint {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.error-actions {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 22px;
}

@media (max-width: 480px) {
  .error-page {
    padding: 16px;
  }

  .error-brand {
    top: 16px;
    left: 18px;
  }

  .error-card {
    padding: 28px 18px 22px;
  }

  .error-code {
    font-size: 46px;
  }
}
</style>