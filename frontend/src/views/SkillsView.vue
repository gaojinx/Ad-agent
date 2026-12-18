<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh, Search } from '@element-plus/icons-vue'

import { createSkill, getSkillVersions, rollbackSkill, updateSkill } from '@/api'
import type { SkillItem, SkillVersionItem } from '@/api/types'
import AsyncState from '@/components/common/AsyncState.vue'
import { useAuthStore } from '@/stores/auth'
import { useSkillsStore } from '@/stores/skills'

const store = useSkillsStore()
const authStore = useAuthStore()
/** 技能属于全局配置：普通用户只能查看，启停/删除/重载仅管理员可用 */
const canManage = computed(() => authStore.isAdmin || !authStore.authEnabled)
const keyword = ref('')
const statusFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const detailVisible = ref(false)
const detail = ref<SkillItem | null>(null)
const editVisible = ref(false)
const editMode = ref<'create' | 'edit'>('create')
const saving = ref(false)
const editForm = reactive({
  name: '',
  title: '',
  description: '',
  keywordsText: '',
  priority: 0,
  guidance: '',
  enabled: true,
})
const versions = ref<SkillVersionItem[]>([])
const versionsLoading = ref(false)
const versionsError = ref('')
let versionSeq = 0

const filteredSkills = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return store.skills.filter((skill) => {
    const matchKeyword =
      !kw ||
      skill.title.toLowerCase().includes(kw) ||
      skill.name.toLowerCase().includes(kw) ||
      skill.keywords.some((word) => word.toLowerCase().includes(kw))
    const matchStatus =
      statusFilter.value === 'all' ||
      (statusFilter.value === 'enabled' ? skill.enabled : !skill.enabled)
    return matchKeyword && matchStatus
  })
})

function openDetail(skill: SkillItem): void {
  detail.value = skill
  detailVisible.value = true
  void loadVersions(skill.name)
}

async function loadVersions(name: string): Promise<void> {
  if (!canManage.value) return
  const seq = ++versionSeq
  versionsLoading.value = true
  versionsError.value = ''
  try {
    const result = await getSkillVersions(name)
    if (seq !== versionSeq) return
    versions.value = result
  } catch (error) {
    if (seq !== versionSeq) return
    versions.value = []
    versionsError.value = error instanceof Error ? error.message : '历史版本加载失败'
  } finally {
    if (seq === versionSeq) versionsLoading.value = false
  }
}

function openCreate(): void {
  editMode.value = 'create'
  Object.assign(editForm, {
    name: '',
    title: '',
    description: '',
    keywordsText: '',
    priority: 0,
    guidance: '',
    enabled: true,
  })
  editVisible.value = true
}

function openEdit(skill: SkillItem): void {
  editMode.value = 'edit'
  Object.assign(editForm, {
    name: skill.name,
    title: skill.title,
    description: skill.description,
    keywordsText: skill.keywords.join('，'),
    priority: skill.priority,
    guidance: skill.guidance,
    enabled: skill.enabled,
  })
  editVisible.value = true
  void loadVersions(skill.name)
}

async function saveSkill(): Promise<void> {
  const keywords = editForm.keywordsText
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
  if (!editForm.title.trim()) {
    ElMessage.warning('请填写技能标题')
    return
  }
  if (!keywords.length) {
    ElMessage.warning('至少填写一个触发关键词')
    return
  }
  if (!editForm.guidance.trim()) {
    ElMessage.warning('请填写技能指引正文')
    return
  }
  saving.value = true
  try {
    const payload = {
      title: editForm.title.trim(),
      description: editForm.description.trim(),
      keywords,
      priority: Number(editForm.priority) || 0,
      guidance: editForm.guidance.trim(),
      enabled: editForm.enabled,
    }
    const result =
      editMode.value === 'create'
        ? await createSkill({ name: editForm.name.trim(), ...payload })
        : await updateSkill(editForm.name, payload)
    store.skills = result.items
    store.loaded = true
    store.loadError = ''
    ElMessage.success(editMode.value === 'create' ? '技能已创建' : '技能已保存，上一版本已备份')
    editVisible.value = false
    if (editMode.value === 'edit') {
      const saved = result.items.find((item) => item.name === editForm.name)
      if (saved) detail.value = saved
      void loadVersions(editForm.name)
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存技能失败')
  } finally {
    saving.value = false
  }
}

async function restoreVersion(version: string): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `回滚「${editForm.name}」到版本 ${version}？当前内容会先自动备份，可再次回滚。`,
      '回滚技能版本',
      { type: 'warning', confirmButtonText: '回滚', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const result = await rollbackSkill(editForm.name, version)
    store.skills = result.items
    const saved = result.items.find((item) => item.name === editForm.name)
    if (saved) {
      Object.assign(editForm, {
        title: saved.title,
        description: saved.description,
        keywordsText: saved.keywords.join('，'),
        priority: saved.priority,
        guidance: saved.guidance,
        enabled: saved.enabled,
      })
      detail.value = saved
    }
    ElMessage.success('已回滚到历史版本')
    void loadVersions(editForm.name)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '回滚失败')
  }
}

onMounted(() => {
  void store.load()
})
</script>

<template>
  <div class="settings-view" v-loading="store.loading && store.loaded">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>技能</h1>
          <p v-if="!store.loaded && store.loadError">技能列表加载失败</p>
          <p v-else-if="!store.loaded">正在加载技能列表…</p>
          <p v-else>共 {{ store.skills.length }} 个 · 启用 {{ store.activeCount }} 个</p>
        </div>
        <div class="page-actions">
          <el-button v-if="canManage" type="primary" :icon="Plus" @click="openCreate">
            新建技能
          </el-button>
          <el-button
            v-if="canManage"
            :loading="store.reloading"
            @click="store.reload"
          >
            <el-icon><Refresh /></el-icon>重新加载
          </el-button>
        </div>
      </header>

      <div v-if="store.loading && !store.loaded" class="list-panel">
        <AsyncState variant="loading" title="正在加载技能…" />
      </div>
      <div v-else-if="store.loadError && !store.loaded" class="list-panel">
        <AsyncState
          variant="error"
          title="技能加载失败"
          :description="store.loadError"
          @retry="store.load(true)"
        />
      </div>
      <template v-else>
      <div class="list-toolbar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索技能名称或关键词"
          class="list-search"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select v-model="statusFilter" class="list-filter">
          <el-option label="全部状态" value="all" />
          <el-option label="已启用" value="enabled" />
          <el-option label="已停用" value="disabled" />
        </el-select>
      </div>

      <AsyncState
        v-if="store.loadError"
        inline
        variant="error"
        title="刷新失败，显示的是上次加载的技能"
        :description="store.loadError"
        @retry="store.load(true)"
      />

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head skill-head">
            <span>技能</span>
            <span>关键词</span>
            <span>优先级</span>
            <span>状态</span>
            <span>操作</span>
          </div>

          <div v-for="skill in filteredSkills" :key="skill.name" class="list-row skill-row">
            <div class="list-cell">
              <div class="list-cell-strong" :title="skill.title">
                {{ skill.title }}
                <el-tag v-if="skill.auto" size="small" effect="plain" round class="skill-auto-tag">
                  自动学习
                </el-tag>
              </div>
              <div class="list-cell-sub">{{ skill.name }} · {{ skill.source }}</div>
            </div>

            <div class="list-cell skill-keywords">
              <el-tag v-for="word in skill.keywords" :key="word" size="small" effect="plain" round>
                {{ word }}
              </el-tag>
            </div>

            <div class="list-cell list-cell-strong skill-priority" data-label="优先级">
              {{ skill.priority }}
            </div>

            <div class="list-cell skill-state" data-label="状态">
              <span class="state-badge" :class="{ off: !skill.enabled }">
                {{ skill.enabled ? '启用' : '停用' }}
              </span>
            </div>

            <div class="list-cell list-actions skill-actions">
              <button class="row-action" type="button" @click="openDetail(skill)">查看指引</button>
              <button
                v-if="canManage"
                class="row-action pill"
                type="button"
                @click="openEdit(skill)"
              >
                编辑
              </button>
              <button
                v-if="canManage"
                class="row-action pill"
                type="button"
                :disabled="store.savingName === skill.name"
                @click="store.toggle(skill)"
              >
                {{ skill.enabled ? '停用' : '启用' }}
              </button>
              <button
                v-if="canManage"
                class="row-action danger"
                type="button"
                :disabled="store.savingName === skill.name"
                @click="store.remove(skill)"
              >
                删除
              </button>
            </div>
          </div>

          <AsyncState
            v-if="!filteredSkills.length"
            variant="empty"
            :title="store.skills.length ? '没有匹配的技能' : '暂无技能'"
            :description="
              store.skills.length
                ? '换个关键词或调整状态筛选试试。'
                : '管理员可以点击右上角「新建技能」，或等待系统自动学习沉淀。'
            "
          />
        </div>
      </div>
      </template>
    </div>

    <el-dialog
      v-model="detailVisible"
      :title="detail?.title"
      width="640px"
      append-to-body
      destroy-on-close
      class="skill-detail-dialog"
    >
      <div v-if="detail" class="skill-detail">
        <p class="skill-desc" :title="detail.description">{{ detail.description }}</p>
        <div class="skill-keywords">
          <el-tag
            v-for="word in detail.keywords"
            :key="`${detail.name}-${word}`"
            size="small"
            effect="plain"
            round
          >
            {{ word }}
          </el-tag>
        </div>
        <pre class="skill-guidance">{{ detail.guidance }}</pre>
        <div v-if="canManage" class="skill-versions">
          <p class="skill-versions-title">历史版本（保存内容时自动备份，最多保留 20 个）</p>
          <p v-if="versionsLoading" class="skill-versions-empty">加载中…</p>
          <div v-else-if="versionsError" class="skill-versions-error" role="alert">
            <span>历史版本加载失败：{{ versionsError }}</span>
            <button class="row-action pill" type="button" @click="loadVersions(detail.name)">
              重试
            </button>
          </div>
          <p v-else-if="!versions.length" class="skill-versions-empty">暂无历史版本</p>
          <div v-for="item in versions" :key="item.version" class="skill-version-row">
            <span>{{ item.created_at.replace('T', ' ') }}</span>
            <button class="row-action pill" type="button" @click="restoreVersion(item.version)">
              回滚到此版本
            </button>
          </div>
        </div>
      </div>
    </el-dialog>

    <el-dialog
      v-model="editVisible"
      :title="editMode === 'create' ? '新建技能' : `编辑技能 · ${editForm.name}`"
      width="680px"
      append-to-body
      destroy-on-close
      class="skill-edit-dialog"
    >
      <el-form label-position="top" class="skill-edit-form">
        <el-form-item label="技能标识（小写字母、数字、下划线，创建后不可修改）">
          <el-input v-model="editForm.name" :disabled="editMode === 'edit'" placeholder="例如：weekend_roi_review" />
        </el-form-item>
        <el-form-item label="技能标题">
          <el-input v-model="editForm.title" maxlength="80" placeholder="例如：周末 ROI 复盘" />
        </el-form-item>
        <el-form-item label="简介">
          <el-input v-model="editForm.description" maxlength="500" placeholder="一句话说明这个技能解决什么问题" />
        </el-form-item>
        <el-form-item label="触发关键词（用逗号或换行分隔）">
          <el-input v-model="editForm.keywordsText" placeholder="例如：周末复盘，roi 对比" />
        </el-form-item>
        <el-form-item label="优先级（越大越优先命中）">
          <el-input-number v-model="editForm.priority" :min="-100" :max="1000" />
          <el-switch v-model="editForm.enabled" active-text="启用" inactive-text="停用" class="skill-edit-switch" />
        </el-form-item>
        <el-form-item label="指引正文（Markdown，会注入模型生成 SQL 与结论的过程）">
          <el-input v-model="editForm.guidance" type="textarea" :rows="10" maxlength="20000" show-word-limit />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveSkill">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.skill-versions {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--border-muted);
}
.skill-versions-title {
  margin: 0 0 8px;
  font-size: 12px;
  color: var(--muted);
}
.skill-versions-empty {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
.skill-versions-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--danger, #c2410c);
  overflow-wrap: anywhere;
}
.skill-version-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 0;
  font-size: 12px;
}
.skill-edit-switch {
  margin-left: 16px;
}
@media (max-width: 768px) {
  .skill-head {
    display: none;
  }

  .skill-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    gap: 10px 14px;
    align-items: start;
    min-width: 0;
    padding: 14px;
  }

  .skill-row > .list-cell:first-child,
  .skill-row .skill-keywords,
  .skill-row .skill-actions {
    grid-column: 1 / -1;
  }

  .skill-row > .list-cell:first-child .list-cell-strong {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px 6px;
    overflow: visible;
    line-height: 1.45;
    white-space: normal;
  }

  .skill-row .list-cell-sub {
    overflow-wrap: anywhere;
    line-height: 1.55;
  }

  .skill-row .skill-priority,
  .skill-row .skill-state {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    font-size: 13px;
  }

  .skill-row .skill-priority::before,
  .skill-row .skill-state::before {
    flex: 0 0 100%;
    color: var(--muted);
    font-size: 11px;
    font-weight: 600;
    content: attr(data-label);
  }

  .skill-row .skill-state .state-badge {
    margin-top: 0;
  }

  .skill-row .skill-actions {
    margin-top: 2px;
    padding-top: 10px;
    border-top: 1px solid var(--border-muted);
    gap: 6px;
  }

  .skill-row .row-action {
    min-height: 34px;
    padding: 6px 10px;
    font-size: 13px;
  }
}
</style>
