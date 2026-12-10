<script setup lang="ts">
import { computed } from 'vue'

import { CircleCheckFilled, Monitor, Moon, Sunny } from '@element-plus/icons-vue'

import { useThemeStore, type ThemeMode } from '@/stores/theme'

const themeStore = useThemeStore()

const options: { value: ThemeMode; label: string; description: string; icon: typeof Sunny }[] = [
  { value: 'dark', label: '暗色', description: 'GitHub Dark 风格深色界面，适合夜间与低光环境', icon: Moon },
  { value: 'light', label: '亮色', description: 'GitHub Primer 风格浅色界面，日间阅读更清晰', icon: Sunny },
  { value: 'system', label: '跟随系统', description: '自动匹配操作系统的深浅色偏好', icon: Monitor },
]

const systemPrefersDark = computed(
  () => typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches,
)
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>外观设置</h1>
          <p>选择界面主题，当前生效：{{ themeStore.resolved === 'dark' ? '暗色' : '亮色' }}。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain">
            当前：{{ options.find((item) => item.value === themeStore.mode)?.label }}
          </el-tag>
        </div>
      </header>

      <section class="settings-card">
        <div class="settings-card-head">
          <h2>主题外观</h2>
          <span class="muted">选择立即生效，并持久化到本地</span>
        </div>

        <div class="appearance-grid">
          <button
            v-for="option in options"
            :key="option.value"
            class="appearance-card"
            :class="{ active: themeStore.mode === option.value }"
            type="button"
            @click="themeStore.setMode(option.value)"
          >
            <el-icon
              v-if="themeStore.mode === option.value"
              class="appearance-check"
              :size="16"
            >
              <CircleCheckFilled />
            </el-icon>
            <span class="appearance-icon">
              <el-icon :size="18"><component :is="option.icon" /></el-icon>
            </span>
            <span class="appearance-label">{{ option.label }}</span>
            <span class="appearance-desc">{{ option.description }}</span>
            <span v-if="option.value === 'system'" class="appearance-system">
              系统当前：{{ systemPrefersDark ? '深色' : '浅色' }}
            </span>
          </button>
        </div>
      </section>
    </div>
  </div>
</template>
