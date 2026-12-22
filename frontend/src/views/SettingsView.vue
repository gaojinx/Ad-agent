<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'

import { useUnsavedGuard } from '@/composables/useUnsavedGuard'

import {
  Check,
  Connection,
  Delete,
  EditPen,
  Picture,
  Plus,
  SwitchButton,
  VideoCamera,
  VideoPlay,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  getSettings,
  listSettingsModels,
  saveModelApiKey,
  saveWebSearchApiKey,
  testSettings,
  testWebSearchApi,
  updateSettings,
} from '@/api'
import { ApiError, setSettingsToken } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import type {
  ModelCapability,
  ModelProfile,
  SettingsResponse,
  SettingsUpdate,
} from '@/api/types'

const settings = ref<SettingsResponse | null>(null)
const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const testingModel = ref('')

const models = ref<ModelProfile[]>([])
const activeModel = ref('')
/** 模型角色：引用 models 中的配置名；视觉/联网留空沿用主模型，兜底留空不启用 */
const visionProfile = ref('')
const videoProfile = ref('')
const webProfile = ref('')
const fallbackProfile = ref('')

/** 联网搜索：开关 + 按源保存的检索 Key；留空表示沿用已保存值 */
const webSearchEnabled = ref(true)
const webSearchProvider = ref('bocha')
const webSearchKeys = reactive<Record<string, string>>({ bocha: '', doubao: '' })
/** 当前搜索源的 Key 输入：切换源时各自独立，互不覆盖 */
const webSearchKey = computed({
  get: () => webSearchKeys[webSearchProvider.value] ?? '',
  set: (value: string) => {
    webSearchKeys[webSearchProvider.value] = value
  },
})
const webSearchMaxResults = ref(8)
const webSearchRecency = ref('oneMonth')
const webSearchDoubaoModel = ref('')
const testingSearch = ref(false)
/** API Key 填写后自动保存状态 */
const savingModelKey = ref(false)
const modelKeyHint = ref('')
const modelKeyHintError = ref(false)
const savingWebKey = ref(false)
const webKeyHint = ref('')
const webKeyHintError = ref(false)

/** 搜索源选项：每项 Key 申请入口不同，提示文案随源变化 */
const SEARCH_PROVIDERS = [
  { label: '博查搜索（Bocha）', value: 'bocha' },
  { label: '豆包 · 火山方舟', value: 'doubao' },
]

const editorVisible = ref(false)
const editingIndex = ref(-1)
const addForRole = ref<'' | 'web'>('')
const presetPick = ref('')
const modelOptions = ref<string[]>([])
const modelListFetched = ref(false)
const fetchingModels = ref(false)
const modelPopperOptions = { strategy: 'fixed' as const }
const CAPABILITY_KEYS: ModelCapability[] = ['text', 'vision', 'video']
const CAPABILITY_META: Record<
  ModelCapability,
  { label: string; short: string; description: string }
> = {
  text: { label: '文本对话', short: '文本', description: '主模型、联网模型、兜底模型需要' },
  vision: { label: '图片理解（视觉）', short: '视觉', description: '图片解析视觉模型需要' },
  video: { label: '视频理解', short: '视频', description: '视频读取模型需要，勾选后自动包含视觉' },
}
/** 按常见模型名推断视觉/视频能力，仅作新建/改名时的默认建议，用户可手动调整。 */
const VISION_MODEL_PATTERN =
  /(^|[-_/])vl([-_]|$)|vision|omni|gpt-4o|gpt-4\.1|gpt-4\.5|gpt-4-turbo|gpt-5|(^|[-_/])o[134](-|$)|gemini|claude|doubao-seed|glm-4(?:\.\d+)?v|step-1[vo]|llava|pixtral|internvl|minicpm-v|kimi-latest|flash/i
const VIDEO_MODEL_PATTERN = /gemini|omni|video/i

/** 从服务商 /models 元数据拿到的能力提示（模型名 → 能力），优先于模型名规则。 */
const modelCapabilityHints = ref<Record<string, ModelCapability[]>>({})
const capabilityNote = ref('')

let autoFetchTimer: number | undefined
let lastAutoFetchKey = ''
let modelFetchRequestId = 0
const draft = reactive<ModelProfile & { capabilities: ModelCapability[] }>({
  name: '',
  base_url: '',
  model: '',
  timeout_sec: 60,
  context_window: 512000,
  credit_weight: 1,
  api_key: '',
  capabilities: ['text'],
})
/** 用户手动改过能力勾选后，切换模型名不再覆盖。 */
const capabilityManual = ref(false)

function normalizeCapabilities(raw: ModelCapability[] | undefined): ModelCapability[] {
  const picked = new Set(raw || [])
  if (!picked.size) picked.add('text')
  if (picked.has('video')) picked.add('vision')
  return CAPABILITY_KEYS.filter((key) => picked.has(key))
}

function capabilitiesOf(model: ModelProfile | undefined): ModelCapability[] {
  return normalizeCapabilities(model?.capabilities)
}

function hasCapability(model: ModelProfile | undefined, capability: ModelCapability): boolean {
  return !!model && capabilitiesOf(model).includes(capability)
}

/** 识别优先级：拉取到服务商元数据 → 模型名（model 字段）规则 → 默认文本对话；不看配置名称。 */
function detectCapabilities(modelNameRaw: string): {
  capabilities: ModelCapability[]
  source: 'metadata' | 'name' | 'default'
} {
  const value = modelNameRaw.trim()
  const hint = modelCapabilityHints.value[value]
  if (hint?.length) {
    return { capabilities: normalizeCapabilities(hint), source: 'metadata' }
  }
  if (!value) return { capabilities: ['text'], source: 'default' }
  const picked = new Set<ModelCapability>(['text'])
  if (VISION_MODEL_PATTERN.test(value)) picked.add('vision')
  if (VIDEO_MODEL_PATTERN.test(value)) {
    picked.add('vision')
    picked.add('video')
  }
  const capabilities = CAPABILITY_KEYS.filter((key) => picked.has(key))
  return { capabilities, source: capabilities.length > 1 ? 'name' : 'default' }
}

/** 把识别结果写回表单并记录来源说明；用户仍可手动勾选覆盖。 */
function applyDetectedCapabilities(modelNameRaw: string, announce = false): void {
  const result = detectCapabilities(modelNameRaw)
  draft.capabilities = result.capabilities
  capabilityManual.value = false
  const labels = result.capabilities.map((key) => CAPABILITY_META[key].label).join('、')
  if (result.source === 'metadata') {
    capabilityNote.value = `已按模型「${modelNameRaw.trim()}」的服务商元数据自动识别：${labels}`
  } else if (result.source === 'name') {
    capabilityNote.value = `已按模型名「${modelNameRaw.trim()}」自动识别：${labels}`
  } else {
    capabilityNote.value = `模型「${modelNameRaw.trim() || '未填写'}」未识别到视觉/视频特征，默认：${labels}（可手动勾选）`
  }
  if (!announce) return
  if (result.source === 'metadata') {
    ElMessage.success(`已按服务商元数据识别：${labels}`)
  } else if (result.source === 'name') {
    ElMessage.success(`已按模型名识别：${labels}，请确认是否符合实际`)
  } else {
    ElMessage.info(`未识别到视觉/视频特征，已默认选择：${labels}，可手动勾选`)
  }
}

function redetectCapabilities(): void {
  if (!draft.model.trim()) {
    ElMessage.warning('请先在「模型名」中选择或填写模型，自动识别依据的是模型名而不是配置名称')
    return
  }
  applyDetectedCapabilities(draft.model, true)
}

const textModels = computed(() => models.value.filter((item) => hasCapability(item, 'text')))
const visionModels = computed(() => models.value.filter((item) => hasCapability(item, 'vision')))
const videoModels = computed(() => models.value.filter((item) => hasCapability(item, 'video')))

function roleLacksCapability(profileName: string, capability: ModelCapability): boolean {
  if (!profileName) return false
  const profile = profileByName(profileName)
  return !!profile && !hasCapability(profile, capability)
}

const configuredCount = computed(
  () =>
    models.value.filter(
      (item) => item.configured || !!item.api_key?.trim() || !!item.api_key_masked,
    ).length,
)

/** 卡片左侧的轻量品牌标记：英文取首字母，中文取首字。 */
function modelInitial(name: string): string {
  const value = name.trim()
  const letter = value.match(/[A-Za-z]/)?.[0]
  return (letter || value.slice(0, 1) || 'M').toUpperCase()
}

/** 按配置名查模型详情，供视觉/联网角色卡展示。 */
function profileByName(name: string): ModelProfile | undefined {
  return models.value.find((item) => item.name === name)
}

/** 密钥展示：新填写的 Key 不显示明文，保存后使用后端掩码。 */
function apiKeyLabel(model: ModelProfile): string {
  if (model.api_key?.trim()) return '新密钥待保存'
  if (model.configured) return model.api_key_masked || '已配置'
  return model.api_key_masked || '未配置'
}

function contextLabel(tokens: number): string {
  if (tokens >= 1_000_000) {
    const millions = tokens / 1_000_000
    return `${Number.isInteger(millions) ? millions : millions.toFixed(1)}M`
  }
  return tokens >= 1000 ? `${Math.round(tokens / 1000)}K` : String(tokens)
}

/** 计费权重展示：1 → 1×，2.5 → 2.5×，0.8 → 0.8× */
function weightLabel(value: number | undefined): string {
  const weight = Number(value ?? 1)
  const safe = Number.isFinite(weight) && weight > 0 ? weight : 1
  return `${Number(safe.toFixed(2))}×`
}

/** 用户手动改过上下文窗口后，切换模型名不再覆盖。 */
const contextWindowManual = ref(false)

const CONTEXT_WINDOW_OPTIONS = [
  { label: '128K', value: 128_000 },
  { label: '512K', value: 512_000 },
  { label: '1M', value: 1_000_000 },
]

/** 保留自定义值（含历史上的 64K 等）的显示，避免编辑时被下拉框吞掉。 */
const contextWindowOptions = computed(() => {
  const options = [...CONTEXT_WINDOW_OPTIONS]
  const current = Number(draft.context_window) || 0
  if (current && !options.some((item) => item.value === current)) {
    options.push({ label: contextLabel(current), value: current })
  }
  return options
})

/** 把「200K」「1.5M」「300000」这类输入统一转换成 token 数。 */
function parseContextWindow(raw: unknown): number {
  if (typeof raw === 'number') return Number.isFinite(raw) ? Math.round(raw) : 0
  const text = String(raw ?? '')
    .trim()
    .toLowerCase()
    .replace(/[\s,_]/g, '')
  const matched = text.match(/^(\d+(?:\.\d+)?)([kmw])?$/)
  if (!matched) return 0
  const unit = matched[2]
  const factor = unit === 'm' ? 1_000_000 : unit === 'k' ? 1000 : unit === 'w' ? 10_000 : 1
  return Math.round(Number(matched[1]) * factor)
}

function onContextWindowChange(value: unknown): void {
  contextWindowManual.value = true
  const parsed = parseContextWindow(value)
  if (!parsed) {
    ElMessage.warning('请选择或填写上下文窗口，例如 128K、512K、1M 或 300000')
    draft.context_window = 512_000
    return
  }
  draft.context_window = parsed
}

/** 常见厂商的接入参数：新建配置时按模型名或地址识别，自动带出默认值。 */
interface ProviderPreset {
  key: string
  label: string
  hosts: string[]
  prefixes: string[]
  base_url: string
  context_window: number
  timeout_sec?: number
  /** 常用模型名建议：选中预设后可直接从下拉选择，也可手填或从服务端拉取完整列表 */
  models?: string[]
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    key: 'deepseek',
    label: 'DeepSeek',
    hosts: ['api.deepseek.com'],
    prefixes: ['deepseek'],
    base_url: 'https://api.deepseek.com/v1',
    context_window: 128_000,
    models: ['deepseek-chat', 'deepseek-reasoner'],
  },
  {
    key: 'doubao',
    label: '豆包 · 火山方舟',
    hosts: ['volces.com'],
    prefixes: ['doubao', 'ep-'],
    base_url: 'https://ark.cn-beijing.volces.com/api/v3',
    context_window: 256_000,
    timeout_sec: 120,
    models: ['doubao-seed-2-1-pro-260915', 'doubao-seed-1-6-250615'],
  },
  {
    key: 'qwen',
    label: '通义千问',
    hosts: ['dashscope.aliyuncs.com'],
    prefixes: ['qwen'],
    base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    context_window: 128_000,
    models: ['qwen-max', 'qwen-plus', 'qwen-turbo', 'qwen-long'],
  },
  {
    key: 'kimi',
    label: 'Kimi · Moonshot',
    hosts: ['api.moonshot.cn'],
    prefixes: ['moonshot', 'kimi'],
    base_url: 'https://api.moonshot.cn/v1',
    context_window: 128_000,
    models: ['moonshot-v1-8k', 'moonshot-v1-32k', 'moonshot-v1-128k'],
  },
  {
    key: 'glm',
    label: '智谱 GLM',
    hosts: ['bigmodel.cn'],
    prefixes: ['glm', 'charglm'],
    base_url: 'https://open.bigmodel.cn/api/paas/v4',
    context_window: 128_000,
    models: ['glm-4-plus', 'glm-4-air', 'glm-4-flash'],
  },
  {
    key: 'openai',
    label: 'OpenAI',
    hosts: ['api.openai.com'],
    prefixes: ['gpt', 'o1', 'o3', 'o4'],
    base_url: 'https://api.openai.com/v1',
    context_window: 128_000,
    models: ['gpt-4o', 'gpt-4o-mini', 'gpt-4.1', 'gpt-4.1-mini', 'o4-mini'],
  },
  {
    key: 'claude',
    label: 'Claude',
    hosts: ['api.anthropic.com'],
    prefixes: ['claude'],
    base_url: 'https://api.anthropic.com/v1',
    context_window: 200_000,
  },
  {
    key: 'gemini',
    label: 'Gemini',
    hosts: ['generativelanguage.googleapis.com'],
    prefixes: ['gemini'],
    base_url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    context_window: 1_000_000,
    models: ['gemini-2.5-pro', 'gemini-2.5-flash', 'gemini-2.0-flash'],
  },
  {
    key: 'longcat',
    label: 'LongCat',
    hosts: ['longcat.chat'],
    prefixes: ['longcat'],
    base_url: 'https://api.longcat.chat/openai/v1',
    context_window: 1_000_000,
    models: ['LongCat-2.5'],
  },
  {
    key: 'qiniu',
    label: '七牛云',
    hosts: ['api.qnaigc.com'],
    prefixes: ['qiniu/'],
    base_url: 'https://api.qnaigc.com/v1',
    context_window: 1_000_000,
    timeout_sec: 120,
    models: ['qiniu/conatus-free'],
  },
  {
    key: 'minimax',
    label: 'MiniMax',
    hosts: ['minimax.chat'],
    prefixes: ['minimax', 'abab'],
    base_url: 'https://api.minimax.chat/v1',
    context_window: 128_000,
    models: ['MiniMax-Text-01', 'abab6.5s-chat'],
  },
  {
    key: 'siliconflow',
    label: '硅基流动',
    hosts: ['api.siliconflow.cn'],
    prefixes: [],
    base_url: 'https://api.siliconflow.cn/v1',
    context_window: 128_000,
    models: ['deepseek-ai/DeepSeek-V3', 'Qwen/Qwen2.5-72B-Instruct'],
  },
  {
    key: 'xai',
    label: 'xAI Grok',
    hosts: ['api.x.ai'],
    prefixes: ['grok'],
    base_url: 'https://api.x.ai/v1',
    context_window: 131_072,
    models: ['grok-3-mini', 'grok-3'],
  },
  {
    key: 'openrouter',
    label: 'OpenRouter',
    hosts: ['openrouter.ai'],
    prefixes: [],
    base_url: 'https://openrouter.ai/api/v1',
    context_window: 128_000,
    timeout_sec: 120,
  },
  {
    key: 'groq',
    label: 'Groq',
    hosts: ['api.groq.com'],
    prefixes: [],
    base_url: 'https://api.groq.com/openai/v1',
    context_window: 128_000,
    models: ['llama-3.3-70b-versatile', 'llama-3.1-8b-instant'],
  },
  {
    key: 'qianfan',
    label: '百度千帆',
    hosts: ['qianfan.baidubce.com'],
    prefixes: ['ernie'],
    base_url: 'https://qianfan.baidubce.com/v2',
    context_window: 128_000,
    models: ['ernie-4.0-turbo-8k', 'ernie-speed-128k'],
  },
  {
    key: 'hunyuan',
    label: '腾讯混元',
    hosts: ['api.hunyuan.cloud.tencent.com'],
    prefixes: ['hunyuan'],
    base_url: 'https://api.hunyuan.cloud.tencent.com/v1',
    context_window: 128_000,
    models: ['hunyuan-turbos-latest', 'hunyuan-large'],
  },
  {
    key: 'spark',
    label: '讯飞星火',
    hosts: ['spark-api-open.xf-yun.com'],
    prefixes: ['spark'],
    base_url: 'https://spark-api-open.xf-yun.com/v1',
    context_window: 128_000,
    models: ['4.0Ultra', 'generalv3.5', 'lite'],
  },
  {
    key: 'stepfun',
    label: '阶跃星辰',
    hosts: ['api.stepfun.com'],
    prefixes: ['step'],
    base_url: 'https://api.stepfun.com/v1',
    context_window: 128_000,
    models: ['step-2-16k', 'step-1-8k'],
  },
  {
    key: 'together',
    label: 'Together AI',
    hosts: ['api.together.xyz'],
    prefixes: [],
    base_url: 'https://api.together.xyz/v1',
    context_window: 128_000,
  },
  {
    key: 'ollama',
    label: 'Ollama 本地',
    hosts: ['127.0.0.1:11434', 'localhost:11434'],
    prefixes: [],
    base_url: 'http://127.0.0.1:11434/v1',
    context_window: 128_000,
    models: ['qwen2.5:7b', 'llama3.1:8b'],
  },
]

function presetByModelName(name: string): ProviderPreset | undefined {
  const value = name.trim().toLowerCase()
  if (!value) return undefined
  return PROVIDER_PRESETS.find((preset) =>
    preset.prefixes.some((prefix) => value.startsWith(prefix)),
  )
}

function presetByBaseUrl(url: string): ProviderPreset | undefined {
  const value = url.trim().toLowerCase()
  if (!value) return undefined
  return PROVIDER_PRESETS.find((preset) => preset.hosts.some((host) => value.includes(host)))
}

/** 已有同厂商配置时复用它的地址与命名，避免同一家填出两套地址。 */
function knownProfileFor(preset: ProviderPreset): ModelProfile | undefined {
  return models.value.find((item) =>
    preset.hosts.some((host) => (item.base_url || '').toLowerCase().includes(host)),
  )
}

/** 自动带入的配置名不能和已有配置重名，重名时追加序号。 */
function uniqueModelName(base: string, excludeIndex = -1): string {
  const names = new Set(
    models.value
      .filter((_, index) => index !== excludeIndex)
      .map((item) => item.name.trim()),
  )
  if (!names.has(base)) return base
  let index = 2
  while (names.has(`${base} ${index}`)) index += 1
  return `${base} ${index}`
}

const detectedPreset = computed(
  () => presetByModelName(draft.model) || presetByBaseUrl(draft.base_url),
)

/** 模型名下拉：服务端拉取的列表优先，并合并当前厂商的常用模型建议。 */
const modelSelectOptions = computed(() => {
  const list: string[] = []
  for (const item of modelOptions.value) {
    if (item && !list.includes(item)) list.push(item)
  }
  for (const item of detectedPreset.value?.models || []) {
    if (item && !list.includes(item)) list.push(item)
  }
  const current = draft.model.trim()
  if (current && !list.includes(current)) list.unshift(current)
  return list
})

/** 更换模型名时，若配置名称未被手动修改，则默认同步为模型名；用户仍可自行修改。 */
const nameManual = ref(false)

function onNameInput(): void {
  nameManual.value = true
}

function syncNameFromModel(modelNameRaw: string): void {
  if (nameManual.value) return
  const base = modelNameRaw.trim()
  if (!base) return
  draft.name = uniqueModelName(base, editingIndex.value)
}

/** 选中服务商预设：强制填入该厂商地址、常用窗口和首个建议模型。 */
function onPresetPick(key: string): void {
  const preset = PROVIDER_PRESETS.find((item) => item.key === key)
  if (!preset) return
  const known = knownProfileFor(preset)
  draft.base_url = known?.base_url || preset.base_url
  autoFilledBaseUrl.value = draft.base_url
  if (!contextWindowManual.value) draft.context_window = preset.context_window
  if (preset.timeout_sec && preset.timeout_sec > draft.timeout_sec) {
    draft.timeout_sec = preset.timeout_sec
  }
  if (preset.models?.length) {
    draft.model = preset.models[0]
    syncNameFromModel(draft.model)
  }
  if (!capabilityManual.value) applyDetectedCapabilities(draft.model)
  maybeAutoFetchModels()
}

/** 自动填入的地址，换厂商时可以直接替换；用户手填的不动。 */
const autoFilledBaseUrl = ref('')

/** 只补空缺：用户已填的地址、手动改过的窗口都不动。 */
function applyProviderPreset(preset: ProviderPreset): void {
  const known = knownProfileFor(preset)
  const current = draft.base_url.trim()
  if (!current || current === autoFilledBaseUrl.value) {
    draft.base_url = known?.base_url || preset.base_url
    autoFilledBaseUrl.value = draft.base_url
  }
  if (!contextWindowManual.value) draft.context_window = preset.context_window
  if (preset.timeout_sec && preset.timeout_sec > draft.timeout_sec) {
    draft.timeout_sec = preset.timeout_sec
  }
}

function onModelNameChange(value: unknown): void {
  const modelName = String(value ?? '')
  if (!capabilityManual.value) applyDetectedCapabilities(modelName)
  if (editingIndex.value >= 0) {
    syncNameFromModel(modelName)
    return
  }
  const preset = presetByModelName(modelName)
  if (preset) {
    presetPick.value = preset.key
    applyProviderPreset(preset)
  }
  syncNameFromModel(modelName)
}

/** 手动调整能力勾选：视频理解自动包含视觉；不允许全部取消。 */
function onCapabilitiesChange(value: Array<string | number | boolean>): void {
  capabilityManual.value = true
  const picked = new Set(
    (value || [])
      .map((item) => String(item))
      .filter((item): item is ModelCapability => CAPABILITY_KEYS.includes(item as ModelCapability)),
  )
  if (picked.has('video')) picked.add('vision')
  if (!picked.size) picked.add('text')
  draft.capabilities = CAPABILITY_KEYS.filter((key) => picked.has(key))
  capabilityNote.value = '已手动调整，切换模型名前不会被自动识别覆盖'
}

function onBaseUrlChange(): void {
  maybeAutoFetchModels()
  if (editingIndex.value >= 0) return
  const preset = presetByBaseUrl(draft.base_url)
  if (preset) {
    presetPick.value = preset.key
    applyProviderPreset(preset)
  }
}

function onApiKeyChange(): void {
  maybeAutoFetchModels()
}

/** 主模型切换时清掉同名的兜底，避免失败后调用同一个配置。 */
watch(activeModel, (name) => {
  if (fallbackProfile.value && fallbackProfile.value === name) {
    fallbackProfile.value = ''
  }
})

const baseline = ref('')

function formSnapshot(): string {
  return JSON.stringify({
    models: models.value.map((item) => ({
      name: item.name,
      base_url: item.base_url,
      model: item.model,
      timeout_sec: item.timeout_sec,
      context_window: item.context_window,
      credit_weight: item.credit_weight ?? 1,
      capabilities: capabilitiesOf(item),
      api_key: item.api_key ?? '',
      api_key_masked: item.api_key_masked ?? '',
      configured: item.configured ?? false,
    })),
    activeModel: activeModel.value,
    visionProfile: visionProfile.value,
    videoProfile: videoProfile.value,
    webProfile: webProfile.value,
    fallbackProfile: fallbackProfile.value,
    webSearchEnabled: webSearchEnabled.value,
    webSearchProvider: webSearchProvider.value,
    webSearchKeys: { bocha: webSearchKeys.bocha ?? '', doubao: webSearchKeys.doubao ?? '' },
    webSearchMaxResults: webSearchMaxResults.value,
    webSearchRecency: webSearchRecency.value,
    webSearchDoubaoModel: webSearchDoubaoModel.value,
  })
}

const dirty = computed(
  () => !!settings.value && baseline.value !== '' && formSnapshot() !== baseline.value,
)

/** 修改 baseline 中已保存的字段，避免自动保存密钥后仍被标记为「未保存」 */
function patchBaseline(mutator: (snap: Record<string, unknown>) => void): void {
  if (!baseline.value) return
  try {
    const snap = JSON.parse(baseline.value) as Record<string, unknown>
    mutator(snap)
    baseline.value = JSON.stringify(snap)
  } catch {
    /* baseline 不可解析时忽略，后端已保存成功 */
  }
}

function syncBaselineModel(target: ModelProfile, savedName: string): void {
  patchBaseline((snap) => {
    const list = Array.isArray(snap.models)
      ? (snap.models as Record<string, unknown>[])
      : []
    const item = list.find((entry) => entry.name === savedName)
    if (!item) return
    item.api_key = ''
    item.api_key_masked = target.api_key_masked ?? ''
    item.configured = Boolean(target.configured)
  })
}

function syncBaselineWebKey(provider: string): void {
  patchBaseline((snap) => {
    const current =
      snap.webSearchKeys && typeof snap.webSearchKeys === 'object'
        ? { ...(snap.webSearchKeys as Record<string, unknown>) }
        : {}
    current[provider] = ''
    snap.webSearchKeys = current
  })
}

function providerLabel(provider: string): string {
  return SEARCH_PROVIDERS.find((item) => item.value === provider)?.label || provider
}

let modelKeyTimer: number | undefined
let modelKeySaveSeq = 0
let webKeyTimer: number | undefined
let webKeySaveSeq = 0
let pendingWebKey: { provider: string; key: string } | null = null

function clearModelKeyTimer(): void {
  if (modelKeyTimer !== undefined) {
    window.clearTimeout(modelKeyTimer)
    modelKeyTimer = undefined
  }
}

function scheduleModelKeyAutoSave(): void {
  clearModelKeyTimer()
  modelKeyTimer = window.setTimeout(() => {
    modelKeyTimer = undefined
    void autoSaveModelKeyNow()
  }, 600)
}

/** 已有模型填写 API Key 后自动保存到后端，不依赖右上角「保存设置」 */
async function autoSaveModelKeyNow(): Promise<void> {
  clearModelKeyTimer()
  const index = editingIndex.value
  const target = index >= 0 ? models.value[index] : undefined
  const key = draft.api_key?.trim() || ''
  if (!target || !key || savingModelKey.value) return
  const savedName = target.name
  const seq = ++modelKeySaveSeq
  savingModelKey.value = true
  modelKeyHint.value = '正在自动保存密钥…'
  modelKeyHintError.value = false
  try {
    const request = () => saveModelApiKey({ name: savedName, api_key: key })
    let result: Awaited<ReturnType<typeof request>>
    try {
      result = await request()
    } catch (error) {
      if (await handleAuthError(error)) {
        result = await request()
      } else {
        throw error
      }
    }
    const current = models.value.find((item) => item.name === savedName) || target
    current.api_key = current.api_key?.trim() === key ? '' : current.api_key
    current.api_key_masked = result.api_key_masked
    current.configured = true
    syncBaselineModel(current, savedName)
    if (seq === modelKeySaveSeq && editingIndex.value === index && draft.api_key?.trim() === key) {
      draft.api_key = ''
      modelKeyHint.value = `密钥已自动保存（${result.api_key_masked || '已配置'}）`
      modelKeyHintError.value = false
    }
    ElMessage.success(`「${savedName}」API Key 已自动保存`)
  } catch (error) {
    if (seq === modelKeySaveSeq) {
      const message = error instanceof ApiError ? error.message : '请求失败'
      modelKeyHint.value = `自动保存失败：${message}，请重试或点击「保存设置」`
      modelKeyHintError.value = true
      if (!(error instanceof ApiError && error.status === 401)) {
        ElMessage.error(`「${savedName}」API Key 自动保存失败：${message}`)
      }
    }
  } finally {
    savingModelKey.value = false
    // 保存期间用户又输入了新内容：继续排队自动保存
    if (
      editingIndex.value === index &&
      editorVisible.value &&
      draft.api_key?.trim() &&
      draft.api_key.trim() !== key
    ) {
      scheduleModelKeyAutoSave()
    }
  }
}

function onApiKeyBlur(): void {
  if (editingIndex.value < 0 || !draft.api_key?.trim()) return
  void autoSaveModelKeyNow()
}

function onModelDialogClosed(): void {
  clearModelKeyTimer()
  resetModelFetcher()
  if (editingIndex.value >= 0 && draft.api_key?.trim()) {
    void autoSaveModelKeyNow()
  }
}

watch(
  () => draft.api_key,
  (value) => {
    const key = String(value ?? '').trim()
    if (!key || editingIndex.value < 0 || !editorVisible.value || savingModelKey.value) return
    scheduleModelKeyAutoSave()
  },
)

/** 联网搜索 API Key 填写后自动保存到当前搜索源 */
async function autoSaveWebSearchKeyNow(): Promise<void> {
  if (webKeyTimer !== undefined) {
    window.clearTimeout(webKeyTimer)
    webKeyTimer = undefined
  }
  const task = pendingWebKey
  pendingWebKey = null
  if (!task?.key) return
  if (savingWebKey.value) {
    pendingWebKey = task
    webKeyTimer = window.setTimeout(() => {
      webKeyTimer = undefined
      void autoSaveWebSearchKeyNow()
    }, 250)
    return
  }
  const seq = ++webKeySaveSeq
  savingWebKey.value = true
  webKeyHint.value = '正在自动保存密钥…'
  webKeyHintError.value = false
  try {
    const request = () => saveWebSearchApiKey({ provider: task.provider, api_key: task.key })
    let result: Awaited<ReturnType<typeof request>>
    try {
      result = await request()
    } catch (error) {
      if (await handleAuthError(error)) {
        result = await request()
      } else {
        throw error
      }
    }
    if (settings.value) {
      settings.value.web_search_keys_masked = {
        ...(settings.value.web_search_keys_masked || {}),
        [result.provider]: result.api_key_masked,
      }
      settings.value.web_search_configured = true
    }
    if ((webSearchKeys[task.provider] ?? '').trim() === task.key) {
      webSearchKeys[task.provider] = ''
    }
    syncBaselineWebKey(task.provider)
    if (seq === webKeySaveSeq) {
      webKeyHint.value = `${providerLabel(task.provider)} API Key 已自动保存（${result.api_key_masked || '已配置'}）`
      webKeyHintError.value = false
      ElMessage.success(`${providerLabel(task.provider)} API Key 已自动保存`)
    }
  } catch (error) {
    if (seq === webKeySaveSeq) {
      const message = error instanceof ApiError ? error.message : '请求失败'
      webKeyHint.value = `自动保存失败：${message}，请重试或点击「保存设置」`
      webKeyHintError.value = true
      if (!(error instanceof ApiError && error.status === 401)) {
        ElMessage.error(`${providerLabel(task.provider)} API Key 自动保存失败：${message}`)
      }
    }
  } finally {
    savingWebKey.value = false
  }
}

function onWebSearchKeyInput(): void {
  const key = webSearchKey.value.trim()
  if (!key) return
  pendingWebKey = { provider: webSearchProvider.value, key }
  if (webKeyTimer !== undefined) window.clearTimeout(webKeyTimer)
  webKeyTimer = window.setTimeout(() => {
    webKeyTimer = undefined
    void autoSaveWebSearchKeyNow()
  }, 700)
}

function onWebSearchKeyBlur(): void {
  const key = webSearchKey.value.trim()
  if (!key) return
  pendingWebKey = { provider: webSearchProvider.value, key }
  void autoSaveWebSearchKeyNow()
}

function applySettings(data: SettingsResponse): void {
  settings.value = data
  models.value = (data.llm_models || []).map((item) => ({
    ...item,
    original_name: item.name,
    context_window: Number(item.context_window) || data.llm_context_window || 128000,
    credit_weight: Number(item.credit_weight) > 0 ? Number(item.credit_weight) : 1,
    capabilities: normalizeCapabilities(item.capabilities),
    api_key: '',
  }))
  if (!models.value.length) {
    models.value = [
      {
        name: data.llm_model || '默认模型',
        original_name: data.llm_model || '默认模型',
        base_url: data.llm_base_url,
        model: data.llm_model,
        timeout_sec: data.llm_timeout_sec,
        context_window: data.llm_context_window || 128000,
        credit_weight: 1,
        capabilities: ['text'],
        api_key: '',
        api_key_masked: data.llm_api_key_masked,
      },
    ]
  }
  activeModel.value = data.llm_active_model || models.value[0]?.name || ''
  const names = new Set(models.value.map((item) => item.name))
  // 历史配置可能残留失效角色（例如视觉模型指向已不支持视觉的档位）：加载时自动视为“沿用现有配置”，
  // 保存时把清空后的值写回后端，避免切换主模型一直被旧角色校验拦住
  const droppedRoles: string[] = []
  const pickRole = (saved: string, capability: ModelCapability, label: string): string => {
    if (!saved || !names.has(saved)) return ''
    const profile = models.value.find((item) => item.name === saved)
    if (!hasCapability(profile, capability)) {
      droppedRoles.push(`${label}「${saved}」`)
      return ''
    }
    return saved
  }
  visionProfile.value = pickRole(data.llm_vision_profile, 'vision', '视觉模型')
  videoProfile.value = pickRole(data.llm_video_profile || '', 'video', '视频读取模型')
  webProfile.value = pickRole(data.llm_web_profile || '', 'text', '联网模型')
  const savedFallback = pickRole(data.llm_fallback_profile || '', 'text', '兜底模型')
  fallbackProfile.value =
    savedFallback && savedFallback !== activeModel.value ? savedFallback : ''
  if (droppedRoles.length) {
    ElMessage.warning(
      `${droppedRoles.join('、')}未标识对应能力，已自动改为沿用配置，保存后生效`,
    )
  }
  webSearchEnabled.value = data.web_search_enabled !== false
  webSearchProvider.value = data.web_search_provider || 'bocha'
  webSearchKeys.bocha = ''
  webSearchKeys.doubao = ''
  webSearchMaxResults.value = Number(data.web_search_max_results ?? 8) || 8
  webSearchRecency.value = data.web_search_recency || 'oneMonth'
  webSearchDoubaoModel.value = data.web_search_doubao_model || ''
  baseline.value = formSnapshot()
}

async function load(): Promise<void> {
  loading.value = true
  try {
    applySettings(await getSettings())
  } catch (error) {
    if (await handleAuthError(error)) {
      loading.value = false
      await load()
      return
    }
    ElMessage.error(error instanceof Error ? error.message : '设置加载失败')
  } finally {
    loading.value = false
  }
}

/** 单机模式开启 SETTINGS_TOKEN 鉴权且令牌无效时，弹窗收集令牌并允许重试一次；账号模式 401 交给登录失效流程。 */
async function handleAuthError(error: unknown): Promise<boolean> {
  if (!(error instanceof ApiError) || error.status !== 401) return false
  if (useAuthStore().authEnabled) return false
  try {
    const { value } = await ElMessageBox.prompt(
      '后端已开启设置访问鉴权（SETTINGS_TOKEN），请输入访问令牌后重试。令牌仅保存在当前标签页。',
      '需要访问令牌',
      {
        confirmButtonText: '确认',
        cancelButtonText: '取消',
        inputType: 'password',
        inputPlaceholder: 'X-Settings-Token',
      },
    )
    if (value?.trim()) {
      setSettingsToken(value.trim())
      return true
    }
  } catch {
    /* 用户取消 */
  }
  return false
}

function validateModels(): string | null {
  if (!models.value.length) return '至少保留一个模型配置'
  const names = new Set<string>()
  for (const [index, item] of models.value.entries()) {
    const name = item.name.trim()
    if (!name) return `第 ${index + 1} 个模型缺少名称`
    if (names.has(name)) return `模型名称重复：${name}`
    names.add(name)
    if (!/^https?:\/\//i.test(item.base_url.trim())) {
      return `模型「${name}」的 Base URL 需以 http:// 或 https:// 开头`
    }
    if (!item.model.trim()) return `模型「${name}」缺少模型名`
    if (item.timeout_sec < 5 || item.timeout_sec > 300) {
      return `模型「${name}」的超时需在 5~300 秒之间`
    }
    if (item.context_window < 2048 || item.context_window > 2_000_000) {
      return `模型「${name}」的上下文窗口需在 2,048~2,000,000 tokens 之间`
    }
    if (!(Number(item.credit_weight) >= 0.1) || Number(item.credit_weight) > 20) {
      return `模型「${name}」的计费权重需在 0.1~20 之间`
    }
  }
  if (!names.has(activeModel.value)) return '请选择一个当前使用的模型'
  const roleIssues = [
    roleCapabilityError(activeModel.value, 'text', '当前使用模型'),
    roleCapabilityError(visionProfile.value, 'vision', '视觉模型'),
    roleCapabilityError(videoProfile.value, 'video', '视频读取模型'),
    roleCapabilityError(webProfile.value, 'text', '联网模型'),
    roleCapabilityError(fallbackProfile.value, 'text', '兜底模型'),
  ].filter((item): item is string => !!item)
  if (roleIssues.length) return roleIssues[0]
  return null
}

/** 角色指向的模型缺少对应能力时返回错误提示；角色留空或模型不存在时不拦截。 */
function roleCapabilityError(
  profileName: string,
  capability: ModelCapability,
  roleLabel: string,
): string | null {
  if (!profileName) return null
  const profile = profileByName(profileName)
  if (!profile || hasCapability(profile, capability)) return null
  return `${roleLabel}「${profileName}」未标识支持「${CAPABILITY_META[capability].label}」，请在对应模型编辑中勾选该能力，或更换模型`
}

async function runSettingsAction(action: () => Promise<void>): Promise<void> {
  try {
    await action()
  } catch (error) {
    if (await handleAuthError(error)) {
      // 重试也包进 try/catch：令牌再错/接口失败时异常不能逃逸，
      // 否则调用方的 saving/testing 标记复位代码不会执行，按钮永久 loading
      try {
        await action()
      } catch (retryError) {
        if (!(retryError instanceof ApiError && retryError.status === 401)) {
          ElMessage.error(
            retryError instanceof ApiError ? retryError.message : '请求失败，请稍后重试',
          )
        }
      }
      return
    }
    ElMessage.error(error instanceof ApiError ? error.message : '请求失败，请稍后重试')
  }
}

async function save(): Promise<void> {
  const message = validateModels()
  if (message) {
    ElMessage.warning(message)
    return
  }

  const payload: SettingsUpdate = {
    llm_models: models.value.map((item) => ({
      name: item.name.trim(),
      original_name:
        item.original_name && item.original_name !== item.name.trim()
          ? item.original_name
          : undefined,
      base_url: item.base_url.trim(),
      model: item.model.trim(),
      timeout_sec: item.timeout_sec,
      context_window: item.context_window,
      credit_weight: Number(item.credit_weight) || 1,
      capabilities: capabilitiesOf(item),
      api_key: item.api_key?.trim() ? item.api_key.trim() : undefined,
      api_key_masked: item.api_key_masked,
      configured: item.configured,
    })),
    llm_active_model: activeModel.value,
    llm_vision_profile: visionProfile.value,
    llm_video_profile: videoProfile.value,
    llm_web_profile: webProfile.value,
    llm_fallback_profile: fallbackProfile.value,
    web_search_enabled: webSearchEnabled.value,
    web_search_provider: webSearchProvider.value,
    web_search_keys: Object.fromEntries(
      Object.entries(webSearchKeys)
        .map(([name, value]) => [name, String(value ?? '').trim()])
        .filter(([, value]) => !!value),
    ),
    web_search_api_key: webSearchKey.value.trim() || undefined,
    web_search_max_results: webSearchMaxResults.value,
    web_search_recency: webSearchRecency.value,
    web_search_doubao_model: webSearchDoubaoModel.value.trim() || undefined,
  }

  saving.value = true
  try {
    await runSettingsAction(async () => {
      applySettings(await updateSettings(payload))
      ElMessage.success('模型配置已保存，新请求生效')
      window.dispatchEvent(new Event('ad-agent:settings-updated'))
    })
  } finally {
    saving.value = false
  }
}

async function runTest(): Promise<void> {
  testing.value = true
  try {
    await runSettingsAction(async () => {
      const result = await testSettings()
      if (result.ok) {
        ElMessage.success(`连接成功 · ${result.model}，延迟 ${result.latency_ms} ms`)
      } else {
        ElMessage.error(`连接失败 · ${result.error || '未知错误'}，请检查 Base URL 与 API Key 后重试`)
      }
    })
  } finally {
    testing.value = false
  }
}

/** 测试单个模型卡片的配置，允许使用尚未保存的新 Key。 */
async function testModel(index: number): Promise<void> {
  const model = models.value[index]
  if (!model) return
  const baseUrl = model.base_url.trim()
  const modelName = model.model.trim()
  if (!baseUrl || !modelName) {
    ElMessage.warning('请先填写 Base URL 和模型名')
    return
  }
  if (testing.value || testingModel.value) return

  testingModel.value = model.name
  try {
    await runSettingsAction(async () => {
      const result = await testSettings({
        profile_name: model.name,
        base_url: baseUrl,
        model: modelName,
        timeout_sec: model.timeout_sec,
        api_key: model.api_key?.trim() || undefined,
      })
      if (result.ok) {
        ElMessage.success(
          `「${model.name}」连接成功 · ${result.model}，延迟 ${result.latency_ms} ms`,
        )
      } else {
        ElMessage.error(`「${model.name}」连接失败 · ${result.error || '未知错误'}`)
      }
    })
  } finally {
    testingModel.value = ''
  }
}

/** 用当前填写的 Key（未填则用已保存的）实际检索一次，验证联网是否可用。 */
async function testWebSearch(): Promise<void> {
  if (testingSearch.value) return
  testingSearch.value = true
  try {
    await runSettingsAction(async () => {
      const result = await testWebSearchApi({
        provider: webSearchProvider.value,
        api_key: webSearchKey.value.trim() || undefined,
        max_results: webSearchMaxResults.value,
        recency: webSearchRecency.value,
        model: webSearchDoubaoModel.value.trim() || undefined,
      })
      if (result.ok) {
        ElMessage.success(`联网检索可用 · 返回 ${result.count} 条结果`)
      } else {
        ElMessage.error(`联网检索不可用 · ${result.error || '未知错误'}`)
      }
    })
  } finally {
    testingSearch.value = false
  }
}

/** 每次打开/关闭模型弹窗时清掉上一轮拉取，避免定时器或迟到响应写到新弹窗。 */
function resetModelFetcher(): void {
  if (autoFetchTimer !== undefined) {
    window.clearTimeout(autoFetchTimer)
    autoFetchTimer = undefined
  }
  lastAutoFetchKey = ''
  modelFetchRequestId += 1
  fetchingModels.value = false
}

function openAddModel(forRole: '' | 'web' = ''): void {
  resetModelFetcher()
  clearModelKeyTimer()
  modelKeySaveSeq += 1
  modelKeyHint.value = ''
  modelKeyHintError.value = false
  addForRole.value = forRole
  editingIndex.value = -1
  presetPick.value = ''
  draft.name = uniqueModelName(`模型 ${models.value.length + 1}`)
  draft.original_name = undefined
  draft.base_url = ''
  draft.model = ''
  draft.timeout_sec = 60
  draft.context_window = 512000
  draft.credit_weight = 1
  draft.api_key = ''
  draft.capabilities = ['text']
  capabilityManual.value = false
  modelCapabilityHints.value = {}
  capabilityNote.value = ''
  modelOptions.value = []
  modelListFetched.value = false
  contextWindowManual.value = false
  nameManual.value = false
  autoFilledBaseUrl.value = ''
  editorVisible.value = true
}

function openEditModel(index: number): void {
  const target = models.value[index]
  if (!target) return
  resetModelFetcher()
  clearModelKeyTimer()
  modelKeySaveSeq += 1
  modelKeyHint.value = ''
  modelKeyHintError.value = false
  addForRole.value = ''
  editingIndex.value = index
  draft.name = target.name
  draft.original_name = target.original_name || target.name
  draft.base_url = target.base_url
  draft.model = target.model
  draft.timeout_sec = target.timeout_sec
  draft.context_window = target.context_window || settings.value?.llm_context_window || 512000
  draft.credit_weight = Number(target.credit_weight) > 0 ? Number(target.credit_weight) : 1
  draft.api_key = ''
  draft.capabilities = [...capabilitiesOf(target)]
  capabilityManual.value = false
  modelCapabilityHints.value = {}
  capabilityNote.value = ''
  modelOptions.value = target.model ? [target.model] : []
  modelListFetched.value = false
  nameManual.value = false
  autoFilledBaseUrl.value = ''
  const detected = presetByModelName(target.model) || presetByBaseUrl(target.base_url)
  presetPick.value = detected?.key || ''
  editorVisible.value = true
}

/** 点击候选模型列表中的模型，直接写回模型名并联动厂商预设。 */
function selectModelOption(name: string): void {
  if (!name || draft.model === name) return
  draft.model = name
  onModelNameChange(name)
}

/** 自动拉取只在信息齐备时静默进行，失败不打扰用户手动填写。 */
async function fetchModelOptions(options: { silent?: boolean } = {}): Promise<void> {
  if (fetchingModels.value) return
  const baseUrl = draft.base_url.trim()
  if (!/^https?:\/\//i.test(baseUrl)) {
    if (!options.silent) ElMessage.warning('请先填写 Base URL')
    return
  }
  const apiKey = draft.api_key?.trim() || ''
  if (!apiKey && editingIndex.value < 0) {
    if (!options.silent) ElMessage.warning('请先填写 API Key')
    return
  }

  const requestId = ++modelFetchRequestId
  fetchingModels.value = true
  try {
    let result: Awaited<ReturnType<typeof listSettingsModels>> | undefined
    await runSettingsAction(async () => {
      result = await listSettingsModels({
        base_url: baseUrl,
        api_key: apiKey,
        profile_name:
          editingIndex.value >= 0 ? models.value[editingIndex.value]?.name : undefined,
      })
    })
    if (requestId !== modelFetchRequestId) return
    if (!result) return
    const fetched = Array.from(
      new Set(result.models.map((item) => String(item).trim()).filter(Boolean)),
    )
    if (!result.ok || !fetched.length) {
      if (!options.silent) ElMessage.warning(result.error || '未获取到模型列表，请手动填写模型名')
      return
    }
    const current = draft.model.trim()
    modelOptions.value = current && !fetched.includes(current) ? [current, ...fetched] : fetched
    modelCapabilityHints.value = result.capabilities || {}
    modelListFetched.value = true
    if (!current) {
      draft.model = fetched[0]
      syncNameFromModel(draft.model)
      if (!capabilityManual.value) applyDetectedCapabilities(draft.model)
    } else if (!capabilityManual.value) {
      // 列表拉回后拿到了服务商元数据，用更可靠的元数据刷新一次当前模型能力
      applyDetectedCapabilities(current)
    }
    if (!options.silent) {
      ElMessage.success(`已获取 ${fetched.length} 个模型，可从下方列表或下拉框选择`)
    }
  } finally {
    if (requestId === modelFetchRequestId) fetchingModels.value = false
  }
}

/** 地址与密钥都填好、且还没有模型列表时，自动拉一次候选模型。 */
function maybeAutoFetchModels(): void {
  if (!editorVisible.value || fetchingModels.value) return
  const baseUrl = draft.base_url.trim()
  const apiKey = draft.api_key?.trim() || ''
  if (!/^https?:\/\//i.test(baseUrl)) return
  if (editingIndex.value < 0 && !apiKey) return
  if (modelOptions.value.length) return
  const key = `${baseUrl}|${apiKey || 'saved'}|${editingIndex.value}`
  if (key === lastAutoFetchKey) return
  lastAutoFetchKey = key
  if (autoFetchTimer !== undefined) window.clearTimeout(autoFetchTimer)
  autoFetchTimer = window.setTimeout(() => {
    autoFetchTimer = undefined
    if (!editorVisible.value || fetchingModels.value || modelOptions.value.length) return
    void fetchModelOptions({ silent: true })
  }, 600)
}

function validateDraft(): string | null {
  draft.context_window = parseContextWindow(draft.context_window)
  const name = draft.name.trim()
  if (!name) return '配置名称不能为空'
  if (models.value.some((item, index) => index !== editingIndex.value && item.name.trim() === name)) {
    return `模型名称重复：${name}`
  }
  if (!/^https?:\/\//i.test(draft.base_url.trim())) return 'Base URL 需以 http:// 或 https:// 开头'
  if (!draft.model.trim()) return '模型名不能为空'
  if (draft.timeout_sec < 5 || draft.timeout_sec > 300) return '超时需在 5~300 秒之间'
  if (draft.context_window < 2048 || draft.context_window > 2_000_000) {
    return '上下文窗口需在 2,048~2,000,000 tokens 之间'
  }
  if (!(Number(draft.credit_weight) >= 0.1) || Number(draft.credit_weight) > 20) {
    return '计费权重需在 0.1~20 之间'
  }
  if (!normalizeCapabilities(draft.capabilities).length) {
    return '至少选择一种模型支持能力'
  }
  return null
}

function saveModel(): void {
  const message = validateDraft()
  if (message) {
    ElMessage.warning(message)
    return
  }
  if (editingIndex.value >= 0) {
    const target = models.value[editingIndex.value]
    if (!target) return
    const oldName = target.name
    target.original_name = target.original_name || oldName
    target.name = draft.name.trim()
    target.base_url = draft.base_url.trim()
    target.model = draft.model.trim()
    target.timeout_sec = draft.timeout_sec
    target.context_window = draft.context_window
    target.credit_weight = Number(draft.credit_weight) || 1
    target.capabilities = normalizeCapabilities(draft.capabilities)
    if (draft.api_key?.trim()) target.api_key = draft.api_key.trim()
    if (activeModel.value === oldName) activeModel.value = target.name
    if (visionProfile.value === oldName) visionProfile.value = target.name
    if (videoProfile.value === oldName) videoProfile.value = target.name
    if (webProfile.value === oldName) webProfile.value = target.name
    if (fallbackProfile.value === oldName) fallbackProfile.value = target.name
  } else {
    const addedName = draft.name.trim()
    const addedCapabilities = normalizeCapabilities(draft.capabilities)
    models.value.push({
      name: addedName,
      original_name: addedName,
      base_url: draft.base_url.trim(),
      model: draft.model.trim(),
      timeout_sec: draft.timeout_sec,
      context_window: draft.context_window,
      credit_weight: Number(draft.credit_weight) || 1,
      capabilities: addedCapabilities,
      api_key: draft.api_key?.trim() || '',
      api_key_masked: '',
      configured: false,
    })
    if (addForRole.value === 'web') {
      if (addedCapabilities.includes('text')) {
        webProfile.value = addedName
        ElMessage.success(`已添加「${addedName}」并设为联网模型，点击右上角「保存设置」生效`)
      } else {
        ElMessage.warning(`已添加「${addedName}」，但未勾选「文本对话」能力，未设为联网模型`)
      }
    }
  }
  addForRole.value = ''
  editorVisible.value = false
  if (editingIndex.value < 0) {
    // 新增模型（含刚填写的 API Key）立即落库，避免只关闭弹窗没点右上角保存导致配置/密钥丢失
    void save()
  }
}

async function removeModel(index: number): Promise<void> {
  if (models.value.length <= 1) {
    ElMessage.warning('至少保留一个模型配置')
    return
  }
  try {
    await ElMessageBox.confirm(`确定删除「${models.value[index].name}」吗？`, '删除模型', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  const [removed] = models.value.splice(index, 1)
  if (activeModel.value === removed?.name) activeModel.value = models.value[0]?.name || ''
  if (fallbackProfile.value && fallbackProfile.value === activeModel.value) {
    fallbackProfile.value = ''
  }
  if (visionProfile.value === removed?.name) visionProfile.value = ''
  if (videoProfile.value === removed?.name) videoProfile.value = ''
  if (webProfile.value === removed?.name) webProfile.value = ''
  if (fallbackProfile.value === removed?.name) fallbackProfile.value = ''
}

useUnsavedGuard({
  scope: 'model',
  label: 'AI 模型配置',
  isDirty: () => dirty.value,
})

onMounted(() => {
  void load()
})

onBeforeUnmount(() => {
  if (autoFetchTimer !== undefined) {
    window.clearTimeout(autoFetchTimer)
    autoFetchTimer = undefined
  }
  clearModelKeyTimer()
  if (webKeyTimer !== undefined) {
    window.clearTimeout(webKeyTimer)
    webKeyTimer = undefined
  }
})
</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>AI 模型配置</h1>
          <p>保存后对新请求生效。</p>
        </div>
        <div class="page-actions">
          <el-tag
            size="small"
            type="warning"
            effect="light"
            class="dirty-tag"
            :class="{ show: dirty }"
          >未保存</el-tag>
          <el-button :loading="loading" @click="load">重置</el-button>
          <el-button type="primary" :loading="saving" :disabled="!dirty" @click="save">
            保存设置
          </el-button>
        </div>
      </header>

      <div class="list-toolbar model-toolbar">
        <div class="model-toolbar-copy">
          <div class="model-toolbar-title">模型服务</div>
          <span class="muted">共 {{ models.length }} 个配置 · 已配置密钥 {{ configuredCount }} 个</span>
        </div>
        <div class="toolbar-end">
          <el-button :loading="testing" :disabled="!!testingModel" @click="runTest">测试当前模型</el-button>
          <el-button type="primary" :icon="Plus" @click="openAddModel()">添加模型</el-button>
        </div>
      </div>

      <div class="model-list">
        <article
          v-for="(model, index) in models"
          :key="index"
          class="model-card"
          :class="{ active: activeModel === model.name }"
        >
          <div class="model-card-main">
            <div class="model-avatar" aria-hidden="true">{{ modelInitial(model.name) }}</div>
            <div class="model-card-content">
              <div class="model-card-heading">
                <span class="model-card-name" :title="model.name">{{ model.name }}</span>
                <span class="model-cap-tags" aria-label="模型支持能力">
                  <span
                    v-for="capability in capabilitiesOf(model)"
                    :key="capability"
                    class="model-cap-tag"
                    :class="`cap-${capability}`"
                    :title="CAPABILITY_META[capability].description"
                  >{{ CAPABILITY_META[capability].short }}</span>
                </span>
                <span v-if="activeModel === model.name" class="model-state-badge">
                  <el-icon><Check /></el-icon>
                  当前使用
                </span>
                <span
                  v-if="activeModel === model.name && !hasCapability(model, 'text')"
                  class="model-state-badge warn"
                >未标识文本对话能力</span>
              </div>
              <div class="model-card-url" :title="model.base_url">{{ model.base_url }}</div>
              <div class="model-meta">
                <span class="model-meta-item">
                  <span class="model-meta-label">模型</span>{{ model.model }}
                </span>
                <span class="model-meta-item">
                  <span class="model-meta-label">上下文</span>{{ contextLabel(model.context_window) }}
                </span>
                <span class="model-meta-item">
                  <span class="model-meta-label">超时</span>{{ model.timeout_sec }}s
                </span>
                <span class="model-meta-item">
                  <span class="model-meta-label">计费权重</span>{{ weightLabel(model.credit_weight) }}
                </span>
                <span class="model-meta-item model-meta-key" :title="apiKeyLabel(model)">
                  <span class="model-meta-label">密钥</span>{{ apiKeyLabel(model) }}
                </span>
              </div>
            </div>
          </div>

          <div class="model-card-actions">
            <el-button
              size="small"
              plain
              class="model-test-btn"
              :loading="testingModel === model.name"
              :disabled="testing || (!!testingModel && testingModel !== model.name)"
              @click="testModel(index)"
            >
              {{ testingModel === model.name ? '测试中' : '测试' }}
            </el-button>
            <span v-if="activeModel === model.name" class="model-use-state">
              <el-icon><Check /></el-icon>
              使用中
            </span>
            <el-button
              v-else
              size="small"
              type="primary"
              plain
              class="model-switch-btn"
              :disabled="!hasCapability(model, 'text')"
              :title="!hasCapability(model, 'text') ? '该模型未标识支持文本对话，不能设为当前使用' : ''"
              @click="activeModel = model.name"
            >
              <el-icon><VideoPlay /></el-icon>
              设为当前
            </el-button>
            <span
              v-if="activeModel !== model.name && fallbackProfile === model.name"
              class="model-use-state model-fallback-state"
              title="主模型连续失败后自动切换到该配置；点击取消兜底"
              @click="fallbackProfile = ''"
            >
              <el-icon><SwitchButton /></el-icon>
              兜底
            </span>
            <el-button
              v-else-if="activeModel !== model.name"
              size="small"
              plain
              class="model-switch-btn model-fallback-btn"
              :disabled="!hasCapability(model, 'text')"
              :title="!hasCapability(model, 'text') ? '该模型未标识支持文本对话，不能设为兜底' : '主模型连续失败后自动切换到该配置'"
              @click="fallbackProfile = model.name"
            >
              设为兜底
            </el-button>
            <button
              class="model-icon-btn"
              type="button"
              title="编辑模型"
              aria-label="编辑模型"
              @click="openEditModel(index)"
            >
              <el-icon><EditPen /></el-icon>
            </button>
            <button
              class="model-icon-btn danger"
              type="button"
              title="删除模型"
              aria-label="删除模型"
              @click="removeModel(index)"
            >
              <el-icon><Delete /></el-icon>
            </button>
          </div>
        </article>

        <article class="model-card model-role-card" :class="{ active: !!visionProfile }">
          <div class="model-card-main">
            <div class="model-avatar model-role-avatar" aria-hidden="true">
              <el-icon><Picture /></el-icon>
            </div>
            <div class="model-card-content">
              <div class="model-card-heading">
                <span class="model-card-name">视觉模型</span>
                <span v-if="visionProfile" class="model-state-badge">
                  <el-icon><Check /></el-icon>
                  已指定
                </span>
                <span v-else class="model-state-badge neutral">沿用现有配置</span>
                <span
                  v-if="roleLacksCapability(visionProfile, 'vision')"
                  class="model-state-badge warn"
                >当前模型未标识支持视觉</span>
              </div>
              <div class="model-card-url">仅筛选已标识「视觉」能力的模型，用于图片解析</div>
              <div v-if="visionProfile" class="model-meta">
                <span class="model-meta-item">
                  <span class="model-meta-label">模型</span>{{ profileByName(visionProfile)?.model || '—' }}
                </span>
                <span class="model-meta-item model-meta-key" :title="profileByName(visionProfile)?.base_url">
                  <span class="model-meta-label">地址</span>{{ profileByName(visionProfile)?.base_url || '—' }}
                </span>
              </div>
            </div>
          </div>
          <div class="model-card-actions">
            <el-select
              v-model="visionProfile"
              class="model-role-select"
              placeholder="选择支持视觉的模型"
              clearable
              filterable
            >
              <el-option
                v-for="model in visionModels"
                :key="`vision-${model.name}`"
                :label="model.name"
                :value="model.name"
              >
                <div class="model-role-option">
                  <span>{{ model.name }}</span>
                  <span class="model-role-option-model">{{ model.model }}</span>
                </div>
              </el-option>
              <template #empty>
                <div class="model-role-empty">
                  暂无已标识支持视觉的模型<br />
                  请点击模型卡片的编辑按钮勾选「图片理解（视觉）」
                </div>
              </template>
            </el-select>
          </div>
        </article>

        <article class="model-card model-role-card" :class="{ active: !!videoProfile }">
          <div class="model-card-main">
            <div class="model-avatar model-role-avatar" aria-hidden="true">
              <el-icon><VideoCamera /></el-icon>
            </div>
            <div class="model-card-content">
              <div class="model-card-heading">
                <span class="model-card-name">视频读取模型</span>
                <span v-if="videoProfile" class="model-state-badge">
                  <el-icon><Check /></el-icon>
                  已指定
                </span>
                <span v-else class="model-state-badge neutral">沿用视觉模型 / 主模型</span>
                <span
                  v-if="roleLacksCapability(videoProfile, 'video')"
                  class="model-state-badge warn"
                >当前模型未标识支持视频</span>
              </div>
              <div class="model-card-url">仅筛选已标识「视频」能力的模型，用于短视频关键帧与画面文字识别</div>
              <div v-if="videoProfile" class="model-meta">
                <span class="model-meta-item">
                  <span class="model-meta-label">模型</span>{{ profileByName(videoProfile)?.model || '—' }}
                </span>
                <span class="model-meta-item model-meta-key" :title="profileByName(videoProfile)?.base_url">
                  <span class="model-meta-label">地址</span>{{ profileByName(videoProfile)?.base_url || '—' }}
                </span>
              </div>
            </div>
          </div>
          <div class="model-card-actions">
            <el-select
              v-model="videoProfile"
              class="model-role-select"
              placeholder="选择支持视频的模型"
              clearable
              filterable
            >
              <el-option
                v-for="model in videoModels"
                :key="`video-${model.name}`"
                :label="model.name"
                :value="model.name"
              >
                <div class="model-role-option">
                  <span>{{ model.name }}</span>
                  <span class="model-role-option-model">{{ model.model }}</span>
                </div>
              </el-option>
              <template #empty>
                <div class="model-role-empty">
                  暂无已标识支持视频的模型<br />
                  请点击模型卡片的编辑按钮勾选「视频理解」（会自动包含视觉）
                </div>
              </template>
            </el-select>
          </div>
        </article>

        <article
          class="model-card model-role-card web-combined"
          :class="{ active: !!webProfile || webSearchEnabled }"
        >
          <div class="model-card-main">
            <div class="model-avatar model-role-avatar" aria-hidden="true">
              <el-icon><Connection /></el-icon>
            </div>
            <div class="model-card-content">
              <div class="model-card-heading">
                <span class="model-card-name">联网模型</span>
                <span v-if="webProfile" class="model-state-badge">
                  <el-icon><Check /></el-icon>
                  已指定
                </span>
                <span v-else class="model-state-badge neutral">沿用主模型</span>
                <span
                  v-if="roleLacksCapability(webProfile, 'text')"
                  class="model-state-badge warn"
                >当前模型未标识支持文本对话</span>
              </div>
              <div class="model-card-url">实时问题优先使用该配置，仅筛选已标识「文本对话」能力的模型</div>
              <div v-if="webProfile" class="model-meta">
                <span class="model-meta-item">
                  <span class="model-meta-label">模型</span>{{ profileByName(webProfile)?.model || '—' }}
                </span>
                <span class="model-meta-item model-meta-key" :title="profileByName(webProfile)?.base_url">
                  <span class="model-meta-label">地址</span>{{ profileByName(webProfile)?.base_url || '—' }}
                </span>
              </div>
            </div>
          </div>
          <div class="model-card-actions">
            <el-select
              v-model="webProfile"
              class="model-role-select"
              placeholder="选择支持文本对话的模型"
              clearable
              filterable
            >
              <el-option
                v-for="model in textModels"
                :key="`web-${model.name}`"
                :label="model.name"
                :value="model.name"
              >
                <div class="model-role-option">
                  <span>{{ model.name }}</span>
                  <span class="model-role-option-model">{{ model.model }}</span>
                </div>
              </el-option>
              <template #empty>
                <div class="model-role-empty">
                  暂无已标识支持文本对话的模型<br />
                  请点击模型卡片的编辑按钮勾选「文本对话」
                </div>
              </template>
            </el-select>
            <el-button
              class="model-role-add"
              :icon="Plus"
              @click="openAddModel('web')"
            >
              添加
            </el-button>
          </div>

          <div class="web-search-block">
            <div class="web-search-head">
              <span class="web-search-title">联网搜索</span>
              <span v-if="webSearchEnabled" class="model-state-badge">
                <el-icon><Check /></el-icon>
                已开启
              </span>
              <span v-else class="model-state-badge neutral">已关闭</span>
              <div class="web-search-controls">
                <span class="search-switch-label">{{ webSearchEnabled ? '已启用' : '已停用' }}</span>
                <el-switch v-model="webSearchEnabled" />
                <el-button
                  class="model-role-test"
                  :loading="testingSearch"
                  @click="testWebSearch"
                >
                  测试连接
                </el-button>
              </div>
            </div>
            <div class="search-fields">
              <label class="search-field">
                <span class="search-field-label">搜索源</span>
                <el-select v-model="webSearchProvider" class="search-field-control">
                  <el-option
                    v-for="provider in SEARCH_PROVIDERS"
                    :key="provider.value"
                    :label="provider.label"
                    :value="provider.value"
                  />
                </el-select>
              </label>
              <label class="search-field">
                <span class="search-field-label">API Key</span>
                <el-input
                  v-model="webSearchKey"
                  class="search-field-control"
                  type="password"
                  name="web-search-api-key"
                  autocomplete="new-password"
                  show-password
                  :placeholder="settings?.web_search_keys_masked?.[webSearchProvider] || (webSearchProvider === 'doubao' ? '填写方舟 API Key' : '填写博查 API Key')"
                  @input="onWebSearchKeyInput"
                  @blur="onWebSearchKeyBlur"
                />
              </label>
              <label class="search-field">
                <span class="search-field-label">默认条数</span>
                <el-input-number
                  v-model="webSearchMaxResults"
                  class="search-field-control"
                  :min="1"
                  :max="20"
                  controls-position="right"
                />
              </label>
              <label v-if="webSearchProvider === 'bocha'" class="search-field">
                <span class="search-field-label">时间范围</span>
                <el-select v-model="webSearchRecency" class="search-field-control">
                  <el-option label="不限" value="" />
                  <el-option label="一天内" value="oneDay" />
                  <el-option label="一周内" value="oneWeek" />
                  <el-option label="一月内" value="oneMonth" />
                  <el-option label="一年内" value="oneYear" />
                </el-select>
              </label>
              <label v-else class="search-field">
                <span class="search-field-label">方舟模型</span>
                <el-input
                  v-model="webSearchDoubaoModel"
                  class="search-field-control"
                  placeholder="doubao-seed-2-1-pro-260915"
                />
              </label>
            </div>
            <div
              v-if="webKeyHint"
              class="field-hint autosave-hint"
              :class="{ error: webKeyHintError }"
            >
              <span>{{ webKeyHint }}</span>
            </div>
          </div>
        </article>
      </div>
    </div>

    <el-dialog
      v-model="editorVisible"
      :title="editingIndex >= 0 ? '编辑模型' : '添加模型'"
      width="560px"
      class="model-editor-dialog"
      append-to-body
      @closed="onModelDialogClosed"
    >
      <div class="model-dialog-lead">
        <span class="model-dialog-kicker">OpenAI 兼容接口</span>
        <span v-if="addForRole === 'web'" class="model-dialog-kicker model-dialog-kicker-sub">
          添加后自动设为联网模型
        </span>
      </div>

      <el-form label-position="top" class="model-dialog-form">
        <section class="model-form-section">
          <h3>基础信息</h3>
          <el-form-item label="服务商预设">
            <el-select
              v-model="presetPick"
              class="full-width"
              filterable
              clearable
              placeholder="选择服务商，自动填入地址和常用模型"
              @change="onPresetPick"
            >
              <el-option
                v-for="preset in PROVIDER_PRESETS"
                :key="preset.key"
                :label="preset.label"
                :value="preset.key"
              />
            </el-select>
            <div class="field-hint">
              <span>已内置 {{ PROVIDER_PRESETS.length }} 家服务商；也可直接填写任意 OpenAI 兼容接口</span>
            </div>
          </el-form-item>
          <el-form-item label="配置名称">
            <el-input
              v-model="draft.name"
              maxlength="64"
              placeholder="默认等于模型名，可自行修改"
              @input="onNameInput"
            />
          </el-form-item>
        </section>

        <section class="model-form-section">
          <h3>连接信息</h3>
          <el-form-item label="Base URL">
            <el-input
              v-model="draft.base_url"
              placeholder="https://api.longcat.chat/openai/v1"
              @change="onBaseUrlChange"
            />
          </el-form-item>
          <el-form-item label="API Key">
            <el-input
              v-model="draft.api_key"
              type="password"
              show-password
              autocomplete="new-password"
              :placeholder="
                editingIndex >= 0 && models[editingIndex]?.configured
                  ? '已配置，留空表示不修改；重新填写将自动保存'
                  : '请输入 API Key，填写后自动保存'
              "
              @change="onApiKeyChange"
              @blur="onApiKeyBlur"
            />
            <div v-if="editingIndex >= 0" class="field-hint">
              <span>当前 Key：{{ models[editingIndex]?.api_key_masked || '未配置' }}</span>
              <span>填写后自动保存到服务器，无需等待右上角「保存设置」</span>
            </div>
            <div
              v-if="modelKeyHint"
              class="field-hint autosave-hint"
              :class="{ error: modelKeyHintError }"
            >
              <span>{{ modelKeyHint }}</span>
            </div>
          </el-form-item>
        </section>

        <section class="model-form-section">
          <h3>模型参数</h3>
          <el-form-item label="模型名">
            <el-select
              v-model="draft.model"
              class="full-width"
              filterable
              allow-create
              default-first-option
              clearable
              :loading="fetchingModels"
              :popper-options="modelPopperOptions"
              placeholder="输入或选择模型名"
              @change="onModelNameChange"
            >
              <el-option v-for="item in modelSelectOptions" :key="item" :label="item" :value="item" />
            </el-select>
            <div class="model-fetch-row">
              <span class="muted">
                <template v-if="modelOptions.length">
                  已加载 {{ modelOptions.length }} 个模型
                </template>
                <template v-else-if="detectedPreset?.models?.length">
                  已内置 {{ detectedPreset.models.length }} 个常用模型，可点右侧获取账号全部模型
                </template>
                <template v-else>支持从服务端自动读取</template>
                <template v-if="detectedPreset">
                  · 已识别 {{ detectedPreset.label }}
                </template>
              </span>
              <button
                type="button"
                class="model-fetch-btn"
                :disabled="fetchingModels"
                @click="fetchModelOptions()"
              >
                {{ fetchingModels ? '获取中…' : '获取模型列表' }}
              </button>
            </div>
            <div
              v-if="modelListFetched && modelOptions.length"
              class="model-option-list"
              role="listbox"
              aria-label="已获取的模型列表"
            >
              <button
                v-for="item in modelOptions"
                :key="item"
                type="button"
                role="option"
                class="model-option-item"
                :class="{ active: item === draft.model }"
                :aria-selected="item === draft.model"
                @click="selectModelOption(item)"
              >
                <span class="model-option-name">{{ item }}</span>
                <Check v-if="item === draft.model" class="model-option-check" />
              </button>
            </div>
          </el-form-item>
          <div class="form-grid">
            <el-form-item label="请求超时（秒）">
              <el-input-number
                v-model="draft.timeout_sec"
                :min="5"
                :max="300"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
            <el-form-item label="上下文窗口（tokens）">
              <el-select
                v-model="draft.context_window"
                class="full-width"
                filterable
                allow-create
                default-first-option
                :reserve-keyword="false"
                placeholder="选择或输入，如 128K / 300000"
                @change="onContextWindowChange"
              >
                <el-option
                  v-for="item in contextWindowOptions"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="计费权重">
              <el-input-number
                v-model="draft.credit_weight"
                :min="0.1"
                :max="20"
                :step="0.1"
                :precision="2"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
          </div>
          <el-form-item label="支持能力">
            <div class="model-cap-row">
              <el-checkbox-group
                v-model="draft.capabilities"
                class="model-cap-checkboxes"
                @change="onCapabilitiesChange"
              >
                <el-checkbox-button
                  v-for="capability in CAPABILITY_KEYS"
                  :key="capability"
                  :value="capability"
                >
                  {{ CAPABILITY_META[capability].label }}
                </el-checkbox-button>
              </el-checkbox-group>
              <el-button size="small" @click="redetectCapabilities">自动识别</el-button>
            </div>
            <div v-if="capabilityNote" class="model-cap-note">{{ capabilityNote }}</div>
            <div class="field-hint">
              <span>自动识别依据的是「模型名」字段（如 qwen-vl-max），不是上方配置名称；文本用于主模型/联网/兜底，视觉用于图片解析，视频用于短视频读取（勾选视频自动包含视觉）</span>
            </div>
          </el-form-item>
          <div class="field-hint">
            <span>可选 128K / 512K / 1M，也可直接输入数值或带单位（如 300000、1.5M）</span>
          </div>
          <div class="field-hint">
            <span>计费权重：1 = 按原始 tokens 计费，2 = 同样 tokens 扣 2 倍额度（1 积分 = 10,000 tokens，高成本/视觉模型可设为 2~3）</span>
          </div>
        </section>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" @click="saveModel">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 模型配置：参考 CC Switch 的供应商卡片，一行一个服务，当前使用项高亮 */
.model-toolbar {
  align-items: flex-end;
  margin-bottom: 16px;
}

.model-toolbar-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.model-toolbar-title {
  font-size: 15px;
  font-weight: 650;
}

.model-list {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-bottom: 16px;
}

.model-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 15px 18px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
  transition:
    border-color 0.18s ease,
    background 0.18s ease,
    transform 0.45s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.45s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.model-card:hover {
  border-color: color-mix(in srgb, var(--border) 62%, var(--brand));
  transform: translateY(-4px);
  box-shadow: 0 14px 30px rgba(31, 35, 40, 0.12);
}

.model-card.active {
  border-color: color-mix(in srgb, var(--brand) 55%, var(--border));
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--brand) 6%, var(--panel)),
    var(--panel) 42%
  );
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--brand) 10%, transparent);
}

.model-card-main {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
  flex: 1;
}

.model-avatar {
  display: grid;
  flex: none;
  place-items: center;
  width: 38px;
  height: 38px;
  border-radius: 11px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 15px;
  font-weight: 700;
  line-height: 1;
}

.model-card.active .model-avatar {
  background: var(--brand);
  color: #fff;
}

.model-card-content {
  min-width: 0;
  flex: 1;
}

.model-card-heading {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.model-card-name {
  overflow: hidden;
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-state-badge {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 3px;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(63, 185, 80, 0.13);
  color: var(--success);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}

.model-state-badge.warn {
  background: var(--warning-bg);
  color: var(--warning);
}

.model-cap-tags {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
}

.model-cap-tag {
  padding: 1px 6px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}

.model-cap-tag.cap-text {
  border-color: var(--border);
  background: var(--app-bg);
  color: var(--muted);
}

.model-cap-tag.cap-vision {
  border-color: color-mix(in srgb, var(--brand) 26%, transparent);
  background: color-mix(in srgb, var(--brand) 10%, transparent);
  color: var(--brand);
}

.model-cap-tag.cap-video {
  border-color: color-mix(in srgb, var(--warning) 28%, transparent);
  background: color-mix(in srgb, var(--warning) 12%, transparent);
  color: var(--warning);
}

.model-cap-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.model-cap-checkboxes {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.model-cap-note {
  width: 100%;
  margin-top: 6px;
  color: var(--brand);
  font-size: 12px;
  line-height: 1.5;
}

.model-card-url {
  margin-top: 3px;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 14px;
  margin-top: 8px;
}

.model-meta-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  color: var(--text);
  font-size: 11.5px;
}

.model-meta-label {
  color: var(--muted);
}

.model-meta-key {
  max-width: 210px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-card-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
}

.model-use-state {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 86px;
  height: 28px;
  color: var(--success);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.model-switch-btn {
  min-width: 86px;
}

.model-test-btn {
  min-width: 54px;
}

.model-switch-btn :deep(.el-icon) {
  margin-right: 4px;
}

.model-icon-btn {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  cursor: pointer;
  transition:
    color 0.15s ease,
    background 0.15s ease;
}

.model-icon-btn:hover {
  background: var(--app-bg);
  color: var(--text);
}

.model-icon-btn.danger:hover {
  background: var(--danger-bg);
  color: var(--danger);
}

/* 模型角色卡：视觉 / 联网沿用供应商卡片样式，兜底收进模型服务工具栏 */
.model-role-avatar {
  font-size: 18px;
}

.model-role-select {
  flex: none;
  width: 220px;
}

.model-role-add {
  flex: none;
  margin-left: 0;
}

/* 联网模型 + 联网搜索合并为一张卡：上半是模型角色，下半是检索参数 */
.web-combined {
  flex-wrap: wrap;
  align-items: center;
  row-gap: 0;
  column-gap: 18px;
}

.web-combined > .model-card-main {
  flex: 1 1 min(420px, 100%);
  min-width: 0;
}

.web-search-block {
  flex: 1 1 100%;
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--border);
}

.web-search-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.web-search-title {
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
}

.web-search-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-left: auto;
}

/* 联网搜索参数：两列网格，左边缘与「联网搜索」标题对齐 */
.search-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(220px, 1fr));
  gap: 10px 20px;
  margin-top: 12px;
  max-width: 700px;
}

.search-field {
  display: flex;
  align-items: center;
  gap: 10px;
}

.search-field-label {
  flex: none;
  width: 62px;
  font-size: 12px;
  color: var(--muted);
}

.search-field-control {
  flex: 1;
  min-width: 0;
}

.search-switch-label {
  font-size: 12px;
  color: var(--muted);
}

/* 卡内兜底：非当前模型的快捷兜底开关 */
.model-fallback-state {
  color: var(--muted);
  cursor: pointer;
}

.model-fallback-state:hover {
  color: var(--text);
}

.model-role-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.model-role-option-model {
  overflow: hidden;
  color: var(--muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-role-empty {
  padding: 8px 0;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}

@media (max-width: 760px) {
  .model-card {
    align-items: stretch;
    flex-direction: column;
    gap: 12px;
  }

  .model-card-main {
    width: 100%;
  }

  .model-card-actions {
    justify-content: flex-end;
    padding-top: 2px;
  }

  .model-role-select {
    width: 100%;
  }

  /* 窄屏下联网搜索参数改为单列，开关与测试独占一行 */
  .search-fields {
    grid-template-columns: 1fr;
  }

  .web-search-controls {
    margin-left: 0;
    width: 100%;
    justify-content: flex-end;
  }

  .web-combined > .model-card-main {
    flex: 1 1 100%;
  }

  .model-card {
    padding: 12px;
  }

  .model-card-actions {
    flex-wrap: wrap;
    justify-content: flex-start;
  }

  .model-toolbar {
    align-items: stretch;
  }

  .model-toolbar .toolbar-end {
    margin-left: 0;
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  .search-field {
    width: 100%;
  }

  /* 联网搜索参数网格：minmax(220px, 1fr) 两列会在窄屏溢出，改单列 */
  .search-fields {
    grid-template-columns: 1fr;
    gap: 8px;
    max-width: none;
  }

  .web-search-controls {
    margin-left: 0;
    flex-wrap: wrap;
  }

  .model-role-select {
    flex: 1 1 160px;
    width: auto;
    min-width: 0;
  }

  .model-meta-key {
    max-width: 100%;
  }
}

/* 弹窗被 teleport 到 body，需用 :global 保持样式 */
:global(.model-editor-dialog) {
  max-width: calc(100vw - 32px);
  border-radius: 16px;
}

:global(.model-editor-dialog .el-dialog__header) {
  padding-bottom: 10px;
}

:global(.model-editor-dialog .el-dialog__body) {
  padding-top: 0;
  padding-bottom: 4px;
}

:global(.model-dialog-lead) {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--app-bg);
}

:global(.model-dialog-kicker) {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.6;
}

:global(.model-dialog-kicker-sub) {
  background: var(--app-bg);
  border: 1px solid var(--border);
  color: var(--muted);
}

:global(.model-dialog-lead p) {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.55;
}

:global(.model-form-section) {
  padding-top: 16px;
}

:global(.model-form-section + .model-form-section) {
  margin-top: 4px;
  border-top: 1px solid var(--border-muted);
}

:global(.model-form-section h3) {
  margin: 0 0 10px;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 650;
}

:global(.model-form-section .el-form-item:last-child) {
  margin-bottom: 4px;
}

:global(.model-fetch-row) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.5;
}

:global(.model-fetch-btn) {
  flex: none;
  padding: 0;
  border: 0;
  background: none;
  color: var(--brand);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

:global(.model-fetch-btn:hover:not(:disabled)) {
  text-decoration: underline;
  text-underline-offset: 2px;
}

:global(.model-fetch-btn:disabled) {
  opacity: 0.55;
  cursor: wait;
}

:global(.model-option-list) {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
  width: 100%;
  max-height: 156px;
  margin-top: 8px;
  padding: 8px;
  overflow-y: auto;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  background: var(--app-bg);
  overscroll-behavior: contain;
}

:global(.model-option-item) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
  height: 30px;
  padding: 0 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease;
}

:global(.model-option-item:hover) {
  border-color: var(--border);
  background: var(--panel);
}

:global(.model-option-item.active) {
  border-color: color-mix(in srgb, var(--brand) 38%, transparent);
  background: var(--brand-soft);
  color: var(--brand);
  font-weight: 600;
}

:global(.model-option-name) {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

:global(.model-option-check) {
  flex: none;
  width: 13px;
  height: 13px;
}

.autosave-hint {
  color: #15803d;
}

.autosave-hint.error {
  color: #b91c1c;
}

@media (max-width: 560px) {
  :global(.model-option-list) {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
