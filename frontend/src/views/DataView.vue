<script setup lang="ts">
import { computed } from 'vue'

import { Delete, RefreshLeft, Remove } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { useChatStore } from '@/stores/chat'

const chatStore = useChatStore()

const messageCount = computed(() => chatStore.messages.length)
const noticeCount = computed(() => chatStore.notices.length)

const localKeys = ['ad-agent:settings', 'ad-agent:settings-token']

async function confirmAction(message: string): Promise<boolean> {
  try {
    await ElMessageBox.confirm(message, '确认操作', {
      confirmButtonText: '确认',
      cancelButtonText: '取消',
      type: 'warning',
    })
    return true
  } catch {
    return false
  }
}

async function clearConversation(): Promise<void> {
  if (!(await confirmAction('将重置当前对话为空白会话，历史对话仍保留在侧边栏与回收站。'))) return
  chatStore.newConversation()
  ElMessage.success('当前对话已清空')
}

async function clearNotices(): Promise<void> {
  if (!(await confirmAction(`将清空 ${noticeCount.value} 条通知记录。`))) return
  chatStore.clearNotices()
  ElMessage.success('通知已清空')
}

async function clearLocalSettings(): Promise<void> {
  if (!(await confirmAction('将清除浏览器本地保存的模型设置与访问令牌（不影响后端配置）。'))) return
  for (const key of localKeys) window.localStorage.removeItem(key)
  ElMessage.success('本地设置缓存已清除')
}
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="settings-head">
        <div>
          <h1>数据管理</h1>
          <p>管理本地会话数据与浏览器缓存，清空类操作不可恢复，请谨慎确认。</p>
        </div>
        <div class="settings-head-actions">
          <el-tag size="small" effect="plain">浏览器本地数据</el-tag>
        </div>
      </header>

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head manage-head">
            <span>项目</span>
            <span>说明</span>
            <span>操作</span>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><Delete /></el-icon>
                清空当前对话
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              当前 {{ messageCount }} 条消息；仅重置当前会话，历史对话保留在侧边栏与回收站。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button type="danger" plain size="small" :disabled="!messageCount" @click="clearConversation">
                清空
              </el-button>
            </div>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><Remove /></el-icon>
                清空通知记录
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              当前 {{ noticeCount }} 条通知，清空后顶部通知角标归零。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button type="danger" plain size="small" :disabled="!noticeCount" @click="clearNotices">
                清空
              </el-button>
            </div>
          </div>

          <div class="list-row manage-row">
            <div class="list-cell">
              <div class="list-cell-strong">
                <el-icon :size="14"><RefreshLeft /></el-icon>
                清除本地设置缓存
              </div>
            </div>
            <div class="list-cell list-cell-sub">
              移除浏览器保存的模型设置与访问令牌，主题偏好与对话记录保留。
            </div>
            <div class="list-cell list-actions manage-action">
              <el-button size="small" @click="clearLocalSettings">清除</el-button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
