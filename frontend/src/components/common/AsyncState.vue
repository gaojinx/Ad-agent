<script setup lang="ts">
withDefaults(
  defineProps<{
    /** loading：骨架屏；error：加载失败与重试；empty：无数据说明 */
    variant?: 'loading' | 'error' | 'empty'
    title?: string
    description?: string
    retryText?: string
    /** 横向紧凑条：用于刷新失败但页面仍有旧数据时提示 */
    inline?: boolean
    compact?: boolean
  }>(),
  {
    variant: 'empty',
    title: '',
    description: '',
    retryText: '重试',
    inline: false,
    compact: false,
  },
)

const emit = defineEmits<{ retry: [] }>()
</script>

<template>
  <div
    v-if="inline"
    class="async-state is-inline"
    :class="`is-${variant}`"
    role="alert"
  >
    <span class="async-inline-icon" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round">
        <path d="M12 8v5" />
        <circle cx="12" cy="16.6" r="0.9" fill="currentColor" stroke="none" />
      </svg>
    </span>
    <div class="async-inline-text">
      <strong>{{ title }}</strong>
      <span v-if="description">{{ description }}</span>
    </div>
    <button
      v-if="variant === 'error'"
      type="button"
      class="async-retry"
      @click="emit('retry')"
    >
      {{ retryText }}
    </button>
  </div>

  <div
    v-else
    class="async-state"
    :class="[`is-${variant}`, { compact }]"
    :role="variant === 'error' ? 'alert' : 'status'"
    :aria-busy="variant === 'loading' ? 'true' : undefined"
  >
    <template v-if="variant === 'loading'">
      <div class="async-skeleton" aria-hidden="true">
        <div v-for="row in 3" :key="row" class="async-skeleton-row">
          <i class="async-skeleton-dot" />
          <span class="async-skeleton-main">
            <i class="async-skeleton-line" :style="{ width: `${56 - row * 9}%` }" />
            <i class="async-skeleton-line sub" :style="{ width: `${34 - row * 4}%` }" />
          </span>
          <i class="async-skeleton-pill" />
        </div>
      </div>
      <span class="async-loading-text">{{ title || '正在加载…' }}</span>
    </template>

    <template v-else>
      <span class="async-icon" aria-hidden="true">
        <svg
          v-if="variant === 'error'"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M12 3.5 2.8 19a1.4 1.4 0 0 0 1.2 2h16a1.4 1.4 0 0 0 1.2-2L12 3.5Z" />
          <path d="M12 9.5v4.2" />
          <circle cx="12" cy="17" r="0.9" fill="currentColor" stroke="none" />
        </svg>
        <svg
          v-else
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M4 13.5 6.4 5.8A1.6 1.6 0 0 1 8 4.7h8a1.6 1.6 0 0 1 1.6 1.1L20 13.5" />
          <path d="M4 13.5h4.1l1.1 2.3h5.6l1.1-2.3H20v4.8a1.7 1.7 0 0 1-1.7 1.7H5.7A1.7 1.7 0 0 1 4 18.3v-4.8Z" />
          <path d="M9 8.6h6" />
        </svg>
      </span>
      <strong class="async-title">{{ title }}</strong>
      <p v-if="description" class="async-desc">{{ description }}</p>
      <button
        v-if="variant === 'error'"
        type="button"
        class="async-retry"
        @click="emit('retry')"
      >
        <svg
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M20 11a8 8 0 1 0-2.3 6.3" />
          <path d="M20 4.5V11h-6.5" />
        </svg>
        {{ retryText }}
      </button>
      <slot />
    </template>
  </div>
</template>

<style scoped>
.async-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  padding: 56px 20px;
  text-align: center;
  color: var(--muted);
}

.async-state.compact {
  gap: 6px;
  padding: 30px 14px;
}

.async-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  margin-bottom: 2px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--muted) 11%, transparent);
  color: var(--muted);
}

.async-icon svg {
  width: 21px;
  height: 21px;
}

.async-state.is-error .async-icon {
  background: color-mix(in srgb, var(--danger, #ef4444) 11%, transparent);
  color: var(--danger, #ef4444);
}

.async-title {
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.async-desc {
  max-width: 460px;
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.async-retry {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 34px;
  margin-top: 4px;
  padding: 0 14px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--panel);
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    border-color 0.18s ease,
    color 0.18s ease,
    background-color 0.18s ease,
    transform 0.12s ease;
}

.async-retry svg {
  width: 14px;
  height: 14px;
}

.async-retry:hover {
  border-color: color-mix(in srgb, var(--brand, #2563eb) 48%, var(--border));
  color: var(--brand, #2563eb);
}

.async-retry:active {
  transform: scale(0.98);
}

.async-retry:focus-visible {
  outline: 2px solid color-mix(in srgb, var(--brand, #2563eb) 55%, transparent);
  outline-offset: 2px;
}

/* 骨架屏 */
.async-state.is-loading {
  align-items: stretch;
  gap: 12px;
  max-width: 760px;
  margin: 0 auto;
  padding: 20px 18px;
}

.async-skeleton {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.async-skeleton-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: color-mix(in srgb, var(--panel) 72%, transparent);
}

.async-skeleton-dot,
.async-skeleton-line,
.async-skeleton-pill {
  display: block;
  flex: none;
  border-radius: 7px;
  background: linear-gradient(
    90deg,
    var(--border-muted) 20%,
    color-mix(in srgb, var(--muted) 20%, var(--border-muted)) 40%,
    var(--border-muted) 60%
  );
  background-size: 300% 100%;
  animation: async-shimmer 1.5s ease-in-out infinite;
}

.async-skeleton-dot {
  width: 28px;
  height: 28px;
}

.async-skeleton-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
}

.async-skeleton-line {
  height: 10px;
}

.async-skeleton-line.sub {
  height: 8px;
  opacity: 0.72;
}

.async-skeleton-pill {
  width: 58px;
  height: 24px;
  border-radius: 999px;
}

.async-loading-text {
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}

@keyframes async-shimmer {
  0% {
    background-position: 100% 0;
  }
  100% {
    background-position: 0 0;
  }
}

/* 横向提示条 */
.async-state.is-inline {
  flex-direction: row;
  align-items: center;
  justify-content: flex-start;
  gap: 10px;
  margin: 0 0 12px;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--danger, #ef4444) 28%, var(--border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--danger, #ef4444) 7%, var(--panel));
  text-align: left;
}

.async-inline-icon {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--danger, #ef4444) 14%, transparent);
  color: var(--danger, #ef4444);
}

.async-inline-icon svg {
  width: 14px;
  height: 14px;
}

.async-inline-text {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.async-inline-text strong {
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
}

.async-inline-text span {
  color: var(--muted);
}

.async-state.is-inline .async-retry {
  flex: none;
  min-height: 32px;
  margin-top: 0;
  padding: 0 12px;
  font-size: 12.5px;
}

@media (max-width: 640px) {
  .async-state:not(.is-inline) {
    padding: 40px 14px;
  }

  .async-state.is-loading {
    padding: 16px 12px;
  }

  .async-skeleton-row {
    padding: 10px 12px;
  }

  .async-state.is-inline {
    flex-wrap: wrap;
  }

  .async-state.is-inline .async-retry {
    margin-left: 32px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .async-skeleton-dot,
  .async-skeleton-line,
  .async-skeleton-pill {
    animation: none;
  }

  .async-retry {
    transition: none;
  }
}
</style>