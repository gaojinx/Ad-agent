<script setup lang="ts">
import { ArrowDown } from '@element-plus/icons-vue'

/**
 * 统一导出按钮：全站所有「导出」入口使用同一种下拉按钮与菜单样式，
 * 通过 options 声明可用格式，由父组件在 command 事件里执行具体导出。
 */
withDefaults(
  defineProps<{
    options: { value: string; label: string; divided?: boolean }[]
    label?: string
    title?: string
    disabled?: boolean
    loading?: boolean
    size?: 'small' | 'default' | 'large'
  }>(),
  { label: '导出', title: '', disabled: false, loading: false, size: 'small' },
)

const emit = defineEmits<{ (event: 'command', value: string): void }>()
</script>

<template>
  <el-dropdown
    trigger="click"
    :disabled="disabled || loading"
    @command="(command: string | number | object) => emit('command', String(command))"
  >
    <el-button
      :size="size"
      :loading="loading"
      :disabled="disabled || loading"
      :title="title || undefined"
    >
      {{ label }}
      <el-icon class="el-icon--right"><ArrowDown /></el-icon>
    </el-button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item
          v-for="option in options"
          :key="option.value"
          :command="option.value"
          :divided="option.divided"
        >
          {{ option.label }}
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>