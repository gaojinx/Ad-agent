<script setup lang="ts">
import { computed } from 'vue'

import type { AuthRole } from '@/api/types'
import { ROLE_LABELS } from '@/utils/credits'

/**
 * 账号头像：三种身份用三套明确不同的视觉。
 * - 超级管理员：金橙渐变圆角方块 + 金色描边 + 加冕皇冠（最高权限）
 * - 管理员：靛紫渐变圆角方块 + 金色描边 + 皇冠
 * - 普通用户：圆形，按用户名稳定取一组冷/暖渐变（蓝 / 青 / 绿 / 橙 / 玫红），白色首字母
 * 同一个人换页面颜色不变；只依赖用户名与角色，任何列表里都能直接复用。
 */
const props = withDefaults(
  defineProps<{
    name?: string
    role?: AuthRole
    size?: number
  }>(),
  { name: '', role: 'user', size: 26 },
)

/* 普通用户配色：避开管理员专属的紫色，五档冷暖交错，暗色主题下也够亮 */
const USER_GRADIENTS: Array<[string, string]> = [
  ['#3b82f6', '#1d4ed8'],
  ['#06b6d4', '#0e7490'],
  ['#22c55e', '#15803d'],
  ['#f59e0b', '#c2410c'],
  ['#f43f5e', '#be123c'],
]

const isSuper = computed(() => props.role === 'super_admin')
const isAdmin = computed(() => props.role === 'admin' || isSuper.value)
const title = computed(
  () => `${props.name || '未命名账号'} · ${ROLE_LABELS[props.role] ?? ROLE_LABELS.user}`,
)

/** 用户名稳定映射到一档配色，同账号在各页面保持一致 */
const userGradient = computed(() => {
  const raw = (props.name || '?').trim() || '?'
  let hash = 0
  for (let index = 0; index < raw.length; index += 1) {
    hash = (hash * 31 + raw.charCodeAt(index)) % 100000
  }
  return USER_GRADIENTS[hash % USER_GRADIENTS.length]
})

const sizeStyle = computed(
  () =>
    ({
      '--avatar-size': `${props.size}px`,
      ...(isSuper.value
        ? { '--avatar-from': '#f59e0b', '--avatar-to': '#b45309' }
        : isAdmin.value
          ? { '--avatar-from': '#4f46e5', '--avatar-to': '#a855f7' }
          : { '--avatar-from': userGradient.value[0], '--avatar-to': userGradient.value[1] }),
    }) as Record<string, string>,
)
</script>

<template>
  <span
    class="role-avatar"
    :class="isSuper ? 'role-super' : isAdmin ? 'role-admin' : 'role-user'"
    :style="sizeStyle"
    :title="title"
  >
    <svg v-if="isAdmin" class="role-avatar-glyph" viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4.6 18.4h14.8l-1.3-9.6-4.55 3.35L12 4.6l-1.55 7.55L5.9 8.8z" />
      <rect x="4.6" y="19.6" width="14.8" height="1.9" rx="0.95" />
      <circle v-if="isSuper" cx="12" cy="11.4" r="1.5" fill="#7c2d12" />
    </svg>
    <svg v-else class="role-avatar-glyph is-user" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="8.5" r="3.95" />
      <path
        d="M12 13.9c-3.85 0-6.9 2.15-6.9 4.9 0 .75.55 1.2 1.2 1.2h11.4c.65 0 1.2-.45 1.2-1.2 0-2.75-3.05-4.9-6.9-4.9z"
      />
    </svg>
  </span>
</template>

<style scoped>
.role-avatar {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: var(--avatar-size);
  height: var(--avatar-size);
  font-size: calc(var(--avatar-size) * 0.45);
  font-weight: 650;
  line-height: 1;
  letter-spacing: 0.01em;
  user-select: none;
  color: #fff;
  background: linear-gradient(145deg, var(--avatar-from), var(--avatar-to));
  transition:
    transform 0.18s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.18s ease;
}

/* 顶部斜向高光：两种角色共用同一套光泽语言 */
.role-avatar::before {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: linear-gradient(160deg, rgba(255, 255, 255, 0.4), rgba(255, 255, 255, 0) 54%);
  pointer-events: none;
}

.role-avatar:hover {
  transform: translateY(-1px) scale(1.05);
}

/* 管理员：圆角方块 + 金色内描边 */
.role-admin {
  border-radius: calc(var(--avatar-size) * 0.36);
  box-shadow:
    inset 0 0 0 1px rgba(251, 191, 36, 0.45),
    0 1px 2px rgba(79, 70, 229, 0.35);
}

.role-admin:hover {
  box-shadow:
    inset 0 0 0 1px rgba(251, 191, 36, 0.62),
    0 3px 9px rgba(79, 70, 229, 0.34);
}

/* 超级管理员：同款圆角方块，金色高光更亮，便于和普通管理员区分 */
.role-super {
  border-radius: calc(var(--avatar-size) * 0.36);
  box-shadow:
    inset 0 0 0 1.5px rgba(254, 243, 199, 0.85),
    0 1px 3px rgba(180, 83, 9, 0.45);
}

.role-super:hover {
  box-shadow:
    inset 0 0 0 1.5px rgba(254, 243, 199, 1),
    0 3px 10px rgba(180, 83, 9, 0.42);
}

/* 普通用户：正圆 + 白色内描边 */
.role-user {
  border-radius: 50%;
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.32),
    0 1px 2px rgba(15, 23, 42, 0.14);
}

.role-user:hover {
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.46),
    0 3px 9px rgba(15, 23, 42, 0.16);
}

.role-avatar-glyph {
  position: relative;
  z-index: 1;
  width: 70%;
  height: 70%;
  fill: currentColor;
  filter: drop-shadow(0 1px 1px rgba(49, 20, 100, 0.3));
}

/* 人形整体比皇冠瘦，稍微收一点避免顶到边缘 */
.role-avatar-glyph.is-user {
  width: 64%;
  height: 64%;
  filter: drop-shadow(0 1px 1px rgba(15, 23, 42, 0.22));
}
</style>