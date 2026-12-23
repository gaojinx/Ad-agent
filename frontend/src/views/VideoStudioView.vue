<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  CircleCheck,
  DataAnalysis,
  Document,
  Delete,
  DocumentCopy,
  Download,
  EditPen,
  FolderOpened,
  MagicStick,
  Monitor,
  Picture,
  Plus,
  Promotion,
  Refresh,
  Search,
  Tickets,
  Upload,
  VideoCamera,
  VideoPlay,
  View,
  Warning,
} from '@element-plus/icons-vue'

import {
  autoEditVideo,
  autoProduceVideo,
  compareVideoRenderJobs,
  createVideoReviewShare,
  deleteVideoAsset,
  deleteVideoBrand,
  deleteVideoPerformance,
  fetchVideoRenderBlob,
  fetchVideoRenderPackage,
  generateVideoStoryboard,
  getVideoJobStoryboard,
  getVideoPerformanceInsights,
  getVideoRenderJob,
  getVideoRenderStatus,
  getVideoTemplate,
  listVideoAssets,
  listVideoBrands,
  listVideoPerformance,
  getPerformanceLink,
  searchCreatives,
  type CreativeOption,
  bindPerformanceCreative,
  fetchPerformanceData,
  parsePerformanceRow,
  type PerformanceLink,
  listVideoRenderJobs,
  listVideoReviewShares,
  listVideoTemplates,
  optimizeVideoStoryboard,
  preflightVideoStoryboard,
  qualityCheckVideo,
  renderVideoMatrix,
  renderVideoStoryboard,
  revokeVideoReviewShare,
  saveVideoBrand,
  saveVideoPerformance,
  saveVideoStoryboard,
  uploadVideoAsset,
  type VideoAsset,
  type VideoAutoProduceResult,
  type VideoBrandPreset,
  type VideoCompareChange,
  type VideoCompareResult,
  type VideoPerformanceInsights,
  type VideoPerformanceItem,
  type VideoPerformanceList,
  type VideoPlatform,
  type VideoPreflightResult,
  type VideoQualityResult,
  type VideoRenderAspect,
  type VideoRenderJobResult,
  type VideoRenderJobSummary,
  type VideoRenderStatus,
  type VideoReviewShare,
  type VideoStoryboardOptimizeResult,
  type VideoTemplate,
  type VideoTtsVoice,
} from '@/api'
import AsyncState from '@/components/common/AsyncState.vue'
import RollingNumber from '@/components/common/RollingNumber.vue'

interface EditableScene {
  id: string
  duration: number
  bgType: 'color' | 'image' | 'video'
  color: string
  image: string
  video: string
  title: string
  subtitle: string
  voiceover: string
  voice: string
  transition: 'none' | 'fade'
  trimStart: number
  speed: number
  sourceVolume: number
  shotType: string
  cameraMove: string
  visual: string
  action: string
  materialHint: string
}

interface EditableScript {
  theme: string
  goal: string
  audience: string
  sellingPoints: string
  hook: string
  cta: string
  shootingNotes: string
}

interface EditableBrand {
  useBrand: boolean
  presetId: string
  logo: string
  logoPosition: string
  logoScale: number
  logoOpacity: number
  watermarkText: string
  watermarkOpacity: number
  brandColor: string
  disclaimer: string
  outroTitle: string
  outroSubtitle: string
  outroVoiceover: string
  outroDuration: number
}

interface EditableStoryboard {
  name: string
  width: number
  height: number
  fps: number
  bgmPath: string
  bgmVolume: number
  ttsVoice: string
  ttsRate: number
  brand: EditableBrand
  script: EditableScript
  scenes: EditableScene[]
}

interface RevisionFeedbackItem {
  reviewer: string
  decision_label: string
  comment: string
}

interface RevisionContext {
  jobId: string
  file: string
  shareTitle: string
  fromSidecar: boolean
  feedback: RevisionFeedbackItem[]
}

interface TtsVoiceGroup {
  label: string
  options: VideoTtsVoice[]
}

type StudioTool = 'studio' | 'ai' | 'autoedit' | 'assets' | 'history' | 'matrix' | 'optimize' | 'quality'

const TOOL_META: Record<Exclude<StudioTool, 'studio'>, { title: string; subtitle: string }> = {
  ai: {
    title: 'AI 一键成片 / 生成分镜',
    subtitle: '一句话或商品简报生成分镜脚本，可自动完成品牌、配音、预检与渲染',
  },
  autoedit: {
    title: '按脚本从自拍素材粗剪',
    subtitle: '按当前拍摄脚本匹配公司自拍视频，自动选段、剪辑并做质量评估',
  },
  assets: {
    title: '工坊素材库',
    subtitle: '统一管理分镜背景、品牌 Logo 与 BGM 使用的图片 / 视频 / 音频素材',
  },
  history: {
    title: '审片与版本',
    subtitle: '版本对比、审片分享、投放数据回流与投放复盘洞察',
  },
  matrix: {
    title: '模板批量生成',
    subtitle: '用模板占位符 + 变量表一次生成多条投流视频',
  },
  optimize: {
    title: 'AI 优化分镜文案',
    subtitle: '只改写标题、字幕和口播，保留镜头结构、素材与品牌配置',
  },
  quality: {
    title: '视频质量检测报告',
    subtitle: '渲染前 8 维质量评估，或对已渲染成片做实测检测',
  },
}

const activeTool = ref<StudioTool>('studio')
const activeToolMeta = computed(() =>
  activeTool.value === 'studio' ? { title: '视频工坊', subtitle: '' } : TOOL_META[activeTool.value],
)

function backToStudio(): void {
  activeTool.value = 'studio'
}

const route = useRoute()

let sceneSeq = 0
function nextSceneId(): string {
  sceneSeq += 1
  return `s${Date.now().toString(36)}${sceneSeq}`
}

function newScene(): EditableScene {
  return {
    id: nextSceneId(),
    duration: 3,
    bgType: 'color',
    color: '#101828',
    image: '',
    video: '',
    title: '',
    subtitle: '',
    voiceover: '',
    voice: '',
    transition: 'fade',
    trimStart: 0,
    speed: 1,
    sourceVolume: 0,
    shotType: '',
    cameraMove: '',
    visual: '',
    action: '',
    materialHint: '',
  }
}

function emptyScript(): EditableScript {
  return {
    theme: '',
    goal: '',
    audience: '',
    sellingPoints: '',
    hook: '',
    cta: '',
    shootingNotes: '',
  }
}

function emptyBrand(): EditableBrand {
  return {
    useBrand: false,
    presetId: '',
    logo: '',
    logoPosition: 'top-left',
    logoScale: 12,
    logoOpacity: 1,
    watermarkText: '',
    watermarkOpacity: 0.22,
    brandColor: '#2563EB',
    disclaimer: '',
    outroTitle: '',
    outroSubtitle: '',
    outroVoiceover: '',
    outroDuration: 2.5,
  }
}

function emptyEditor(): EditableStoryboard {
  return {
    name: '未命名分镜',
    width: 1080,
    height: 1920,
    fps: 30,
    bgmPath: '',
    bgmVolume: 0.25,
    ttsVoice: '',
    ttsRate: 0,
    brand: emptyBrand(),
    script: emptyScript(),
    scenes: [newScene()],
  }
}

function asText(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return ''
}

function asNumber(value: unknown, fallback: number): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function displayAssetPath(value: unknown): string {
  const text = asText(value).trim()
  if (!text) return ''
  const isAbsolute = /^[A-Za-z]:[\\/]/.test(text) || text.startsWith('/') || text.startsWith('\\\\')
  if (!isAbsolute) return text
  const parts = text.split(/[\\/]/)
  return parts[parts.length - 1] || text
}

function fromStoryboard(raw: Record<string, unknown>): EditableStoryboard {
  const rawScenes = Array.isArray(raw.scenes) ? raw.scenes : []
  const bgm =
    raw.bgm && typeof raw.bgm === 'object' ? (raw.bgm as Record<string, unknown>) : {}
  const tts =
    raw.tts && typeof raw.tts === 'object' ? (raw.tts as Record<string, unknown>) : {}
  const rawBrand =
    raw.brand && typeof raw.brand === 'object' ? (raw.brand as Record<string, unknown>) : {}
  const rawOutro =
    rawBrand.outro && typeof rawBrand.outro === 'object'
      ? (rawBrand.outro as Record<string, unknown>)
      : {}
  const rawScript =
    raw.script && typeof raw.script === 'object' ? (raw.script as Record<string, unknown>) : {}
  const hasBrandConfig = Object.keys(rawBrand).length > 0
  const scenes = rawScenes
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    .map((scene) => {
      const hasVideo = Boolean(asText(scene.video))
      const hasImage = Boolean(asText(scene.image))
      return {
        id: asText(scene.id) || nextSceneId(),
        duration: asNumber(scene.duration, 3),
        bgType: hasVideo ? 'video' : hasImage ? 'image' : 'color',
        color: asText(scene.color) || '#101828',
        image: displayAssetPath(scene.image),
        video: displayAssetPath(scene.video),
        title: asText(scene.title ?? scene.text),
        subtitle: asText(scene.subtitle ?? scene.caption),
        voiceover: asText(scene.voiceover),
        voice: asText(scene.voice),
        transition: asText(scene.transition) === 'fade' ? 'fade' : 'none',
        trimStart: Math.max(0, Math.min(600, asNumber(scene.trim_start, 0))),
        speed: Math.min(2, Math.max(0.5, asNumber(scene.speed, 1))),
        sourceVolume: Math.min(1, Math.max(0, asNumber(scene.source_volume, 0))),
        shotType: asText(scene.shot_type),
        cameraMove: asText(scene.camera_move),
        visual: asText(scene.visual),
        action: asText(scene.action),
        materialHint: asText(scene.material_hint),
      } as EditableScene
    })
  return {
    name: asText(raw.name) || '未命名分镜',
    width: asNumber(raw.width, 1080),
    height: asNumber(raw.height, 1920),
    fps: asNumber(raw.fps, 30),
    bgmPath: displayAssetPath(bgm.path),
    bgmVolume: asNumber(bgm.volume, 0.25),
    ttsVoice: asText(tts.voice),
    ttsRate: asNumber(tts.rate, 0),
    brand: {
      useBrand: hasBrandConfig,
      presetId: asText(rawBrand.preset_id),
      logo: displayAssetPath(rawBrand.logo),
      logoPosition: asText(rawBrand.logo_position) || 'top-left',
      logoScale: Math.round(asNumber(rawBrand.logo_scale, 0.12) * 100),
      logoOpacity: asNumber(rawBrand.logo_opacity, 1),
      watermarkText: asText(rawBrand.watermark_text),
      watermarkOpacity: asNumber(rawBrand.watermark_opacity, 0.22),
      brandColor: asText(rawBrand.brand_color) || '#2563EB',
      disclaimer: asText(rawBrand.disclaimer),
      outroTitle: asText(rawOutro.title),
      outroSubtitle: asText(rawOutro.subtitle),
      outroVoiceover: asText(rawOutro.voiceover),
      outroDuration: asNumber(rawOutro.duration, 2.5),
    },
    script: {
      theme: asText(rawScript.theme),
      goal: asText(rawScript.goal),
      audience: asText(rawScript.audience),
      sellingPoints: asText(rawScript.selling_points),
      hook: asText(rawScript.hook),
      cta: asText(rawScript.cta),
      shootingNotes: asText(rawScript.shooting_notes),
    },
    scenes: scenes.length ? scenes : [newScene()],
  }
}

const loading = ref(false)
const loaded = ref(false)
const loadError = ref('')
const refreshing = ref(false)
const status = ref<VideoRenderStatus | null>(null)
const platforms = ref<VideoPlatform[]>([])
const aspects = ref<VideoRenderAspect[]>([])
const templates = ref<VideoTemplate[]>([])
const templateKeyword = ref('')
const templateLoading = ref(false)
const currentTemplate = ref('')
const assetDir = ref('')

const editor = reactive<EditableStoryboard>(emptyEditor())
const activeSceneIndex = ref(0)
const previewPlaying = ref(false)
const dragIndex = ref<number | null>(null)
const revisionContext = ref<RevisionContext | null>(null)
const packagingJobId = ref('')
let previewTimer: number | undefined

const defaultVoiceLabel = computed(() => {
  const tts = status.value?.tts
  if (!tts) return ''
  const found = tts.voices.find((voice) => (voice.id || voice.name) === tts.default_voice)
  return found?.label || tts.default_voice || ''
})

const ttsVoiceGroups = computed<TtsVoiceGroup[]>(() => {
  const groups: TtsVoiceGroup[] = []
  const map = new Map<string, TtsVoiceGroup>()
  for (const voice of status.value?.tts.voices || []) {
    const groupLabel = voice.group_label || voice.base_label || voice.name
    let group = map.get(groupLabel)
    if (!group) {
      group = { label: groupLabel, options: [] }
      map.set(groupLabel, group)
      groups.push(group)
    }
    group.options.push(voice)
  }
  return groups
})

const editorSignature = computed(() => JSON.stringify(buildStoryboard()))
const hasOutro = computed(() => {
  const brand = editor.brand
  return Boolean(
    brand.useBrand &&
      (brand.outroTitle.trim() || brand.outroSubtitle.trim() || brand.outroVoiceover.trim()),
  )
})
const totalDuration = computed(() => {
  const scenesTotal = editor.scenes.reduce((sum, scene) => sum + Math.max(0, Number(scene.duration) || 0), 0)
  const outro = hasOutro.value
    ? Math.min(8, Math.max(1, Number(editor.brand.outroDuration) || 2.5))
    : 0
  return scenesTotal + outro
})
const currentScene = computed<EditableScene>(
  () => editor.scenes[activeSceneIndex.value] || editor.scenes[0],
)
const filteredTemplates = computed(() => {
  const key = templateKeyword.value.trim().toLowerCase()
  if (!key) return templates.value
  return templates.value.filter(
    (tpl) =>
      tpl.name.toLowerCase().includes(key) ||
      tpl.placeholders.some((item) => item.toLowerCase().includes(key)),
  )
})
const activePlatform = computed<VideoPlatform | null>(
  () => platforms.value.find((item) => item.id === platformId.value) || null,
)

const platformId = ref('douyin')
const variants = ref<string[]>([])
const preflight = ref<VideoPreflightResult | null>(null)
const preflightLoading = ref(false)
const preflightError = ref('')
const preflightDirty = ref(false)

const saving = ref(false)
const savedName = ref('')
const rendering = ref(false)
const renderError = ref('')
const renderResult = ref<VideoRenderJobResult | null>(null)

function buildStoryboard(): Record<string, unknown> {
  const scenes = editor.scenes.map((scene, index) => {
    const item: Record<string, unknown> = {
      id: scene.id || `s${index + 1}`,
      duration: Math.max(0.4, Number(scene.duration) || 0.4),
      transition: scene.transition,
    }
    if (scene.bgType === 'color') item.color = scene.color || '#101828'
    else if (scene.bgType === 'image') item.image = scene.image.trim()
    else {
      item.video = scene.video.trim()
      const trimStart = Math.max(0, Math.min(600, Number(scene.trimStart) || 0))
      const speed = Math.min(2, Math.max(0.5, Number(scene.speed) || 1))
      const sourceVolume = Math.min(1, Math.max(0, Number(scene.sourceVolume) || 0))
      if (trimStart > 0) item.trim_start = Number(trimStart.toFixed(2))
      if (speed !== 1) item.speed = Number(speed.toFixed(2))
      if (sourceVolume > 0) item.source_volume = Number(sourceVolume.toFixed(2))
    }
    if (scene.title.trim()) item.title = scene.title.trim()
    if (scene.subtitle.trim()) item.subtitle = scene.subtitle.trim()
    if (scene.voiceover.trim()) item.voiceover = scene.voiceover.trim()
    if (scene.voice.trim()) item.voice = scene.voice.trim()
    if (scene.shotType.trim()) item.shot_type = scene.shotType.trim()
    if (scene.cameraMove.trim()) item.camera_move = scene.cameraMove.trim()
    if (scene.visual.trim()) item.visual = scene.visual.trim()
    if (scene.action.trim()) item.action = scene.action.trim()
    if (scene.materialHint.trim()) item.material_hint = scene.materialHint.trim()
    return item
  })
  const payload: Record<string, unknown> = {
    version: 1,
    name: editor.name.trim() || '未命名分镜',
    width: Math.round(Number(editor.width) || 1080),
    height: Math.round(Number(editor.height) || 1920),
    fps: Math.round(Number(editor.fps) || 30),
    scenes,
  }
  const script = editor.script
  if (Object.values(script).some((value) => value.trim())) {
    payload.script = {
      theme: script.theme.trim(),
      goal: script.goal.trim(),
      audience: script.audience.trim(),
      selling_points: script.sellingPoints.trim(),
      hook: script.hook.trim(),
      cta: script.cta.trim(),
      shooting_notes: script.shootingNotes.trim(),
    }
  }
  if (editor.bgmPath.trim()) {
    payload.bgm = { path: editor.bgmPath.trim(), volume: asNumber(editor.bgmVolume, 0.25) }
  }
  if (editor.ttsVoice.trim() || Number(editor.ttsRate)) {
    payload.tts = { voice: editor.ttsVoice.trim(), rate: Math.round(Number(editor.ttsRate) || 0) }
  }
  const brand = editor.brand
  if (brand.useBrand) {
    const logo = brand.logo.trim()
    payload.brand = {
      preset_id: brand.presetId.trim(),
      logo,
      logo_position: brand.logoPosition || 'top-left',
      logo_scale: Math.min(0.3, Math.max(0.04, (Number(brand.logoScale) || 12) / 100)),
      logo_opacity: Math.min(1, Math.max(0.1, Number(brand.logoOpacity) || 1)),
      watermark_text: brand.watermarkText.trim(),
      watermark_opacity: Math.min(0.6, Math.max(0.05, Number(brand.watermarkOpacity) || 0.22)),
      brand_color: brand.brandColor || '#2563EB',
      disclaimer: brand.disclaimer.trim(),
      outro: {
        title: brand.outroTitle.trim(),
        subtitle: brand.outroSubtitle.trim(),
        voiceover: brand.outroVoiceover.trim(),
        duration: Math.min(8, Math.max(1, Number(brand.outroDuration) || 2.5)),
      },
    }
  }
  return payload
}

function applyEditor(next: EditableStoryboard): void {
  stopPreview()
  Object.assign(editor, next)
  activeSceneIndex.value = 0
  preflight.value = null
  preflightError.value = ''
  preflightDirty.value = false
  renderResult.value = null
  renderError.value = ''
  savedName.value = ''
  aiNotice.value = []
}

async function refreshTemplates(silent = false): Promise<void> {
  if (!silent) templateLoading.value = true
  try {
    const res = await listVideoTemplates()
    templates.value = res.items
  } catch (error) {
    if (!silent) ElMessage.error(error instanceof Error ? error.message : '模板列表加载失败')
  } finally {
    templateLoading.value = false
  }
}

async function openTemplateByName(name: string, silent = false): Promise<void> {
  templateLoading.value = true
  try {
    const detail = await getVideoTemplate(name)
    applyEditor(fromStoryboard(detail.storyboard))
    revisionContext.value = null
    currentTemplate.value = detail.name
    assetDir.value = detail.asset_dir || 'storyboards'
    backToStudio()
  } catch (error) {
    if (!silent) ElMessage.error(error instanceof Error ? error.message : '模板加载失败')
    else ElMessage.warning(error instanceof Error ? error.message : '模板加载失败')
  } finally {
    templateLoading.value = false
  }
}

function startNewStoryboard(): void {
  applyEditor(emptyEditor())
  revisionContext.value = null
  currentTemplate.value = ''
  assetDir.value = ''
  backToStudio()
  ElMessage.success('已新建空白分镜')
}

function applyAspectSize(item: VideoRenderAspect): void {
  editor.width = item.width
  editor.height = item.height
}

function formatTime(seconds: number): string {
  const value = Math.max(0, Number(seconds) || 0)
  return value >= 60 ? `${Math.floor(value / 60)}分${Math.round(value % 60)}秒` : `${value.toFixed(1)}s`
}

function sceneTime(duration: number | undefined): string {
  return `${Number(duration || 0).toFixed(1)}s`
}

function wrapPlaceholder(name: string): string {
  return '{' + '{' + name + '}' + '}'
}

function clampActiveScene(): void {
  if (activeSceneIndex.value >= editor.scenes.length) {
    activeSceneIndex.value = Math.max(0, editor.scenes.length - 1)
  }
  if (activeSceneIndex.value < 0) activeSceneIndex.value = 0
}

function addScene(): void {
  const last = editor.scenes[editor.scenes.length - 1]
  const next = newScene()
  if (last && last.bgType === 'color') next.color = last.color
  editor.scenes.push(next)
  activeSceneIndex.value = editor.scenes.length - 1
}

function duplicateScene(index: number): void {
  const source = editor.scenes[index]
  if (!source) return
  const copy = JSON.parse(JSON.stringify(source)) as EditableScene
  copy.id = nextSceneId()
  editor.scenes.splice(index + 1, 0, copy)
  activeSceneIndex.value = index + 1
}

function removeScene(index: number): void {
  if (editor.scenes.length <= 1) {
    ElMessage.warning('至少保留 1 个镜头')
    return
  }
  editor.scenes.splice(index, 1)
  clampActiveScene()
}

function moveScene(index: number, delta: number): void {
  const target = index + delta
  if (target < 0 || target >= editor.scenes.length) return
  const [moved] = editor.scenes.splice(index, 1)
  editor.scenes.splice(target, 0, moved)
  activeSceneIndex.value = target
}

function onDragStart(index: number, event: DragEvent): void {
  dragIndex.value = index
  event.dataTransfer?.setData('text/plain', String(index))
  if (event.dataTransfer) event.dataTransfer.effectAllowed = 'move'
}

function onDrop(index: number): void {
  const from = dragIndex.value
  dragIndex.value = null
  if (from === null || from === index || from < 0 || from >= editor.scenes.length) return
  const [moved] = editor.scenes.splice(from, 1)
  editor.scenes.splice(index, 0, moved)
  activeSceneIndex.value = index
}

function stopPreview(): void {
  if (previewTimer) {
    window.clearInterval(previewTimer)
    previewTimer = undefined
  }
  previewPlaying.value = false
}

function togglePreview(): void {
  if (previewPlaying.value) {
    stopPreview()
    return
  }
  if (editor.scenes.length <= 1) return
  previewPlaying.value = true
  previewTimer = window.setInterval(() => {
    if (!editor.scenes.length) {
      stopPreview()
      return
    }
    activeSceneIndex.value = (activeSceneIndex.value + 1) % editor.scenes.length
  }, 1800)
}

const phoneStyle = computed(() => {
  const scene = currentScene.value
  let background = scene?.color || '#101828'
  if (scene?.bgType === 'image') {
    background = 'linear-gradient(145deg, #1e3a5f 0%, #3b82f6 45%, #0f172a 100%)'
  } else if (scene?.bgType === 'video') {
    background = 'linear-gradient(145deg, #3b0764 0%, #7c3aed 45%, #111827 100%)'
  }
  const width = Math.max(1, Number(editor.width) || 1080)
  const height = Math.max(1, Number(editor.height) || 1920)
  const ratio = width / height
  const longSide = 300
  const boxWidth = ratio >= 1 ? longSide : Math.round(longSide * ratio)
  const boxHeight = ratio >= 1 ? Math.round(longSide / ratio) : longSide
  return {
    width: `${boxWidth}px`,
    height: `${boxHeight}px`,
    background,
  }
})

const previewBackgroundLabel = computed(() => {
  const scene = currentScene.value
  if (!scene) return ''
  if (scene.bgType === 'image') return scene.image.trim() ? `图片：${scene.image.trim()}` : '图片背景（未填写路径）'
  if (scene.bgType === 'video') return scene.video.trim() ? `视频：${scene.video.trim()}` : '视频背景（未填写路径）'
  return scene.color
})

const phoneSubtitleStyle = computed(() => {
  const brand = editor.brand
  if (!brand.useBrand || !brand.brandColor) return {}
  return { background: brand.brandColor }
})

watch(editorSignature, () => {
  if (preflight.value) preflightDirty.value = true
})

async function runPreflight(): Promise<void> {
  preflightLoading.value = true
  preflightError.value = ''
  try {
    preflight.value = await preflightVideoStoryboard({
      storyboard: buildStoryboard(),
      asset_dir: assetDir.value,
      platform: platformId.value,
    })
    preflightDirty.value = false
  } catch (error) {
    preflight.value = null
    preflightError.value = error instanceof Error ? error.message : '预检失败'
  } finally {
    preflightLoading.value = false
  }
}

async function saveStoryboard(): Promise<void> {
  if (saving.value) return
  saving.value = true
  try {
    const res = await saveVideoStoryboard(buildStoryboard(), editor.name.trim())
    editor.name = res.name
    currentTemplate.value = res.name
    savedName.value = res.name
    ElMessage.success(`已保存为「${res.name}」，已存入视频渲染分镜库`)
    await refreshTemplates(true)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存分镜失败')
  } finally {
    saving.value = false
  }
}

async function renderNow(): Promise<void> {
  if (rendering.value) return
  rendering.value = true
  renderError.value = ''
  renderResult.value = null
  try {
    const res = await renderVideoStoryboard(buildStoryboard(), variants.value, assetDir.value)
    renderResult.value = res
    if (res.ok) ElMessage.success(`渲染完成：${res.summary.ok}/${res.summary.total} 条校验通过`)
    else ElMessage.warning(`渲染完成，但有 ${res.summary.failed} 条校验未通过`)
  } catch (error) {
    renderError.value = error instanceof Error ? error.message : '渲染失败'
  } finally {
    rendering.value = false
  }
}

async function downloadVideo(path: string, filename: string): Promise<void> {
  try {
    const blob = await fetchVideoRenderBlob(path)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename || 'video.mp4'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 2000)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '下载失败')
  }
}

async function downloadPackage(jobId: string): Promise<void> {
  if (!jobId || packagingJobId.value) return
  packagingJobId.value = jobId
  try {
    const blob = await fetchVideoRenderPackage(jobId)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `视频交付包_${jobId}.zip`
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 2000)
    ElMessage.success('交付包已开始下载（含成片、分镜、SRT 字幕、交付清单、投放数据与审片意见）')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '交付包下载失败')
  } finally {
    packagingJobId.value = ''
  }
}

/* ---------------- 工坊素材库 / 品牌包 / AI 生成分镜 ---------------- */
interface AssetCounts {
  all: number
  image: number
  video: number
  audio: number
}

type AssetKind = 'image' | 'video' | 'audio'

const assets = ref<VideoAsset[]>([])
const assetsLoaded = ref(false)
const assetCounts = ref<AssetCounts>({ all: 0, image: 0, video: 0, audio: 0 })
const assetLimits = ref<Record<string, { bytes: number; label: string }>>({})
const assetDialogVisible = computed({
  get: () => activeTool.value === 'assets',
  set: (value: boolean) => {
    if (value) activeTool.value = 'assets'
    else if (activeTool.value === 'assets') activeTool.value = 'studio'
  },
})
const assetKindTab = ref<AssetKind>('image')
const assetTabs: Array<{ key: AssetKind; label: string }> = [
  { key: 'image', label: '图片' },
  { key: 'video', label: '视频' },
  { key: 'audio', label: '音频' },
]
const assetKeyword = ref('')
const assetUploading = ref(false)
const assetDeleting = ref('')
const assetError = ref('')
const assetFileInput = ref<HTMLInputElement | null>(null)

const imageAssets = computed(() => assets.value.filter((item) => item.kind === 'image'))
const videoAssets = computed(() => assets.value.filter((item) => item.kind === 'video'))
const audioAssets = computed(() => assets.value.filter((item) => item.kind === 'audio'))
const filteredAssets = computed(() => {
  const key = assetKeyword.value.trim().toLowerCase()
  return assets.value.filter((item) => {
    if (item.kind !== assetKindTab.value) return false
    return !key || item.name.toLowerCase().includes(key)
  })
})
const assetAccept = computed(() => {
  if (assetKindTab.value === 'image') return '.png,.jpg,.jpeg,.webp,.bmp,image/*'
  if (assetKindTab.value === 'video') return '.mp4,.mov,.webm,.mkv,.m4v,video/*'
  return '.mp3,.wav,.m4a,.aac,.ogg,.flac,audio/*'
})
const currentAssetLimitLabel = computed(
  () => assetLimits.value[assetKindTab.value]?.label || { image: '20MB', video: '120MB', audio: '30MB' }[assetKindTab.value],
)

function formatBytes(bytes: number): string {
  const value = Math.max(0, Number(bytes) || 0)
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`
  if (value >= 1024) return `${Math.round(value / 1024)} KB`
  return `${value} B`
}

function assetKindLabel(kind: string): string {
  return { image: '图片', video: '视频', audio: '音频' }[kind] || kind
}

async function refreshAssets(silent = true): Promise<void> {
  try {
    const res = await listVideoAssets('all', '')
    assets.value = res.items
    assetCounts.value = res.counts
    assetLimits.value = res.limits
    assetsLoaded.value = true
  } catch (error) {
    if (!silent) assetError.value = error instanceof Error ? error.message : '素材库加载失败'
  }
}

function openAssetDialog(kind: AssetKind = 'image'): void {
  assetKindTab.value = kind
  assetKeyword.value = ''
  assetError.value = ''
  assetDialogVisible.value = true
  void refreshAssets(false)
}

function selectAssetTab(kind: AssetKind): void {
  assetKindTab.value = kind
  assetKeyword.value = ''
}

function triggerAssetUpload(): void {
  assetFileInput.value?.click()
}

async function onAssetFileChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  assetUploading.value = true
  assetError.value = ''
  try {
    const item = await uploadVideoAsset(file)
    assetKindTab.value = (item.kind as AssetKind) || assetKindTab.value
    ElMessage.success(`已上传 ${assetKindLabel(item.kind)}素材「${item.name}」`)
    await refreshAssets(false)
  } catch (error) {
    assetError.value = error instanceof Error ? error.message : '素材上传失败'
  } finally {
    assetUploading.value = false
  }
}

async function removeAsset(item: VideoAsset): Promise<void> {
  if (assetDeleting.value) return
  try {
    await ElMessageBox.confirm(
      `删除素材「${item.name}」？引用它的分镜或品牌包将无法渲染，已渲染成片不受影响。`,
      '删除素材',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  assetDeleting.value = item.name
  assetError.value = ''
  try {
    await deleteVideoAsset(item.name)
    ElMessage.success(`已删除素材「${item.name}」`)
    await refreshAssets(false)
  } catch (error) {
    assetError.value = error instanceof Error ? error.message : '删除素材失败'
  } finally {
    assetDeleting.value = ''
  }
}

async function copyAssetName(name: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(name)
    ElMessage.success(`已复制文件名：${name}`)
  } catch {
    ElMessage.warning('浏览器未允许写入剪贴板，请手动复制文件名')
  }
}

/* ---------------- 品牌包预设 ---------------- */
const brandPresets = ref<VideoBrandPreset[]>([])
const brandSaving = ref(false)
const brandDeleting = ref(false)
const brandPresetName = computed(
  () => brandPresets.value.find((item) => item.id === editor.brand.presetId)?.name || '',
)

async function refreshBrands(silent = true): Promise<void> {
  try {
    const res = await listVideoBrands()
    brandPresets.value = res.items
  } catch (error) {
    if (!silent) ElMessage.error(error instanceof Error ? error.message : '品牌预设加载失败')
  }
}

function applyBrandPreset(presetId: string): void {
  const preset = brandPresets.value.find((item) => item.id === presetId)
  if (!preset) return
  editor.brand = {
    useBrand: true,
    presetId: preset.id,
    logo: preset.logo || '',
    logoPosition: preset.logo_position || 'top-left',
    logoScale: Math.round((Number(preset.logo_scale) || 0.12) * 100),
    logoOpacity: Number(preset.logo_opacity) || 1,
    watermarkText: preset.watermark_text || '',
    watermarkOpacity: Number(preset.watermark_opacity) || 0.22,
    brandColor: preset.brand_color || '#2563EB',
    disclaimer: preset.disclaimer || '',
    outroTitle: preset.outro?.title || '',
    outroSubtitle: preset.outro?.subtitle || '',
    outroVoiceover: preset.outro?.voiceover || '',
    outroDuration: Number(preset.outro?.duration) || 2.5,
  }
  preflightDirty.value = Boolean(preflight.value)
}

function selectBrandPreset(presetId: string): void {
  if (!presetId) {
    editor.brand = { ...emptyBrand(), useBrand: true }
    return
  }
  applyBrandPreset(presetId)
}

async function saveCurrentBrand(): Promise<void> {
  if (brandSaving.value) return
  if (!editor.brand.useBrand) {
    ElMessage.warning('请先开启品牌包开关')
    return
  }
  let name = brandPresetName.value
  try {
    const answer = await ElMessageBox.prompt('给这个品牌包起个名称，后续可一键套用到其它分镜', '保存品牌预设', {
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValue: name || `${editor.name.trim() || '默认'}品牌包`,
      inputPlaceholder: '如：清透研究所品牌包',
      inputValidator: (value: string) => {
        const text = String(value || '').trim()
        if (!text) return '请填写品牌预设名称'
        if (text.length > 40) return '名称不能超过 40 字'
        return true
      },
    })
    name = String(answer.value || '').trim()
  } catch {
    return
  }
  if (!name) return
  brandSaving.value = true
  try {
    const brand = editor.brand
    const res = await saveVideoBrand({
      id: brand.presetId || undefined,
      name,
      logo: brand.logo.trim(),
      logo_position: brand.logoPosition,
      logo_scale: Math.min(0.3, Math.max(0.04, (Number(brand.logoScale) || 12) / 100)),
      logo_opacity: Math.min(1, Math.max(0.1, Number(brand.logoOpacity) || 1)),
      watermark_text: brand.watermarkText.trim(),
      watermark_opacity: Math.min(0.6, Math.max(0.05, Number(brand.watermarkOpacity) || 0.22)),
      brand_color: brand.brandColor || '#2563EB',
      disclaimer: brand.disclaimer.trim(),
      outro: {
        title: brand.outroTitle.trim(),
        subtitle: brand.outroSubtitle.trim(),
        voiceover: brand.outroVoiceover.trim(),
        duration: Math.min(8, Math.max(1, Number(brand.outroDuration) || 2.5)),
      },
    })
    brandPresets.value = res.items
    editor.brand.presetId = res.item.id
    ElMessage.success(`品牌预设「${res.item.name}」已保存`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存品牌预设失败')
  } finally {
    brandSaving.value = false
  }
}

async function deleteCurrentBrand(): Promise<void> {
  const presetId = editor.brand.presetId
  if (!presetId || brandDeleting.value) return
  try {
    await ElMessageBox.confirm(
      `删除品牌预设「${brandPresetName.value || presetId}」？当前分镜里的配置会保留，可继续编辑或另存为新预设。`,
      '删除品牌预设',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  brandDeleting.value = true
  try {
    const res = await deleteVideoBrand(presetId)
    brandPresets.value = res.items
    editor.brand.presetId = ''
    ElMessage.success('品牌预设已删除')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除品牌预设失败')
  } finally {
    brandDeleting.value = false
  }
}

/* ---------------- AI 生成分镜 / 一键成片 / 优化修复 ---------------- */
const aiDialogVisible = computed({
  get: () => activeTool.value === 'ai',
  set: (value: boolean) => {
    if (value) activeTool.value = 'ai'
    else if (activeTool.value === 'ai') activeTool.value = 'studio'
  },
})
const aiGenerating = ref(false)
const aiError = ref('')
const aiNotice = ref<string[]>([])
const aiNoticeTitle = ref('AI 分镜已载入')
const aiMode = ref<'auto' | 'precise'>('auto')
const aiForm = reactive({
  product: '',
  brandName: '',
  sellingPoints: '',
  audience: '',
  platform: 'douyin',
  aspect: '9:16',
  duration: 30,
  sceneCount: 5,
  tone: '高能种草',
  offer: '',
  cta: '点击左下角查看详情',
  extra: '',
})
const aiDurationMin = computed(() => Math.ceil(aiForm.sceneCount * 1.5))
const aiDurationMax = computed(() => aiForm.sceneCount * 8)
const aiToneOptions = computed(() =>
  status.value?.storyboard_tones?.length
    ? status.value.storyboard_tones
    : ['高能种草', '专业测评', '剧情反转', '痛点共情', '限时促销', '知识科普'],
)

// 一键成片：一个自然语言输入框 + 少量开关，其余交给 AI 流水线自动完成
const aiAutoPrompt = ref('')
const aiAutoPlatform = ref('auto')
const aiAutoBrandId = ref('auto')
const aiAutoVoice = ref('auto')
const aiAutoPolish = ref(true)
const aiAutoRender = ref(true)
const aiAutoSamples = [
  '清透控油散粉，夏天通勤女生，哑光控油不假白，第二件半价，高能种草风格',
  '儿童保温杯，316 不锈钢、防漏便携，送给宝妈人群，专业测评风格，20 秒左右',
  '即溶咖啡液，冷热都能冲、0 蔗糖，办公室下午提神，剧情反转开头，买二送一',
]
const aiAutoPlatformOptions = computed(() => [
  { id: 'auto', label: '自动识别平台（默认抖音）' },
  ...platforms.value,
])
const aiAutoBrandOptions = computed(() => {
  const options: Array<{ id: string; label: string }> = [
    {
      id: 'auto',
      label: brandPresets.value.length
        ? `自动套用最近保存的品牌包（${brandPresets.value[0].name}）`
        : '自动（暂无品牌包，将跳过）',
    },
    { id: 'none', label: '不使用品牌包' },
  ]
  for (const preset of brandPresets.value) {
    options.push({ id: preset.id, label: `品牌包：${preset.name}` })
  }
  return options
})
const aiAutoVoiceOptions = computed<VideoTtsVoice[]>(() => status.value?.tts.voices || [])
const aiAutoProgressSteps = [
  'AI 正在理解需求，拆解卖点、人群与投放策略…',
  '正在生成分镜脚本与口播文案…',
  '正在润色前 3 秒钩子、字幕与行动引导…',
  '正在套用品牌包，自动匹配配音音色与 BGM…',
  '正在执行广告法合规检查与投放预检…',
  '正在渲染并校验成片画面、音轨与时长…',
]
const aiAutoProgressIndex = ref(0)
let aiAutoProgressTimer: number | undefined
const aiAutoProgressText = computed(
  () => aiAutoProgressSteps[Math.min(aiAutoProgressIndex.value, aiAutoProgressSteps.length - 1)],
)

const optimizeDialogVisible = computed({
  get: () => activeTool.value === 'optimize',
  set: (value: boolean) => {
    if (value) activeTool.value = 'optimize'
    else if (activeTool.value === 'optimize') activeTool.value = 'studio'
  },
})
const optimizeMode = ref<'optimize' | 'fix'>('optimize')
const optimizeInstruction = ref('')
const optimizeError = ref('')
const optimizing = ref(false)

function startAiProgress(): void {
  stopAiProgress()
  aiAutoProgressIndex.value = 0
  aiAutoProgressTimer = window.setInterval(() => {
    if (aiAutoProgressIndex.value < aiAutoProgressSteps.length - 1) aiAutoProgressIndex.value += 1
  }, 2600)
}

function stopAiProgress(): void {
  if (aiAutoProgressTimer) {
    window.clearInterval(aiAutoProgressTimer)
    aiAutoProgressTimer = undefined
  }
}

function normalizeAiDuration(): void {
  const min = aiDurationMin.value
  const max = aiDurationMax.value
  aiForm.duration = Math.min(max, Math.max(min, Math.round(Number(aiForm.duration) || 30)))
}

function openAiDialog(mode?: 'auto' | 'precise'): void {
  aiError.value = ''
  if (mode === 'precise' || mode === 'auto') aiMode.value = mode
  else aiMode.value = 'auto'
  if (!aiForm.platform) aiForm.platform = platformId.value || 'douyin'
  if (!platforms.value.some((item) => item.id === aiForm.platform)) {
    aiForm.platform = platforms.value[0]?.id || 'douyin'
  }
  const platform = platforms.value.find((item) => item.id === aiForm.platform)
  if (platform?.aspect && !aspects.value.some((item) => item.value === aiForm.aspect)) {
    aiForm.aspect = platform.aspect
  }
  if (aiAutoPlatform.value !== 'auto' && !platforms.value.some((item) => item.id === aiAutoPlatform.value)) {
    aiAutoPlatform.value = 'auto'
  }
  if (
    aiAutoBrandId.value !== 'auto' &&
    aiAutoBrandId.value !== 'none' &&
    !brandPresets.value.some((item) => item.id === aiAutoBrandId.value)
  ) {
    aiAutoBrandId.value = 'auto'
  }
  normalizeAiDuration()
  aiDialogVisible.value = true
}

function onAiPlatformChange(platformIdValue: string): void {
  const platform = platforms.value.find((item) => item.id === platformIdValue)
  if (platform?.aspect) aiForm.aspect = platform.aspect
}

function applyAutoResult(res: VideoAutoProduceResult): void {
  applyEditor(fromStoryboard(res.storyboard))
  revisionContext.value = null
  currentTemplate.value = ''
  assetDir.value = ''
  brandPresetIdReset()
  renderResult.value = res.job || null
  renderError.value = res.error || ''
  preflight.value = res.preflight || null
  preflightDirty.value = false
  void nextTick(() => {
    preflightDirty.value = false
  })
  aiNoticeTitle.value = res.job?.ok ? 'AI 一键成片已完成' : 'AI 一键成片结果'
  const icons: Record<string, string> = { done: '✓', skipped: '·', failed: '!' }
  const lines: string[] = []
  for (const step of res.steps || []) {
    lines.push(`${icons[step.status] || '·'} ${step.name}：${step.detail}`)
  }
  for (const tip of res.suggestions || []) {
    if (tip && !lines.includes(tip)) lines.push(tip)
  }
  aiNotice.value = lines.slice(0, 14)
}

async function runAiAutoProduce(): Promise<void> {
  if (aiGenerating.value) return
  if (aiAutoPrompt.value.trim().length < 2) {
    aiError.value = '请用一句话描述商品和核心卖点，例如：清透控油散粉，通勤女生，控油不假白，第二件半价'
    return
  }
  aiGenerating.value = true
  aiError.value = ''
  startAiProgress()
  try {
    const res = await autoProduceVideo({
      prompt: aiAutoPrompt.value.trim(),
      platform: aiAutoPlatform.value === 'auto' ? 'auto' : aiAutoPlatform.value,
      brand_id: aiAutoBrandId.value,
      voice: aiAutoVoice.value || 'auto',
      polish: aiAutoPolish.value,
      auto_render: aiAutoRender.value,
    })
    applyAutoResult(res)
    aiDialogVisible.value = false
    if (res.job?.ok) {
      ElMessage.success(`AI 一键成片完成：${res.job.job_id}，已载入编辑器并完成预检`)
    } else if (res.ok) {
      ElMessage.success('AI 已完成分镜与配置，结果已载入编辑器')
    } else {
      ElMessage.warning(res.error || '分镜已生成，但自动渲染未通过，请查看提示')
    }
  } catch (error) {
    aiError.value = error instanceof Error ? error.message : 'AI 一键成片失败'
  } finally {
    stopAiProgress()
    aiGenerating.value = false
  }
}

function openOptimizeDialog(mode: 'optimize' = 'optimize'): void {
  optimizeMode.value = mode
  optimizeInstruction.value = ''
  optimizeError.value = ''
  optimizeDialogVisible.value = true
}

function applyOptimizeResult(res: VideoStoryboardOptimizeResult, mode: 'optimize' | 'fix'): void {
  const keepAssetDir = assetDir.value
  const keepRevision = revisionContext.value
  applyEditor(fromStoryboard(res.storyboard))
  assetDir.value = keepAssetDir
  revisionContext.value = keepRevision
  aiNoticeTitle.value = mode === 'fix' ? 'AI 合规修复已完成' : 'AI 优化已完成'
  const lines = [res.summary]
  if (res.changes?.length) lines.push(...res.changes.slice(0, 8))
  lines.push(`广告法命中：${res.compliance_before} → ${res.compliance_after}`)
  aiNotice.value = lines
}

async function runAiOptimize(instruction = ''): Promise<void> {
  if (optimizing.value) return
  optimizing.value = true
  optimizeMode.value = 'optimize'
  optimizeError.value = ''
  try {
    const res = await optimizeVideoStoryboard({
      storyboard: buildStoryboard(),
      mode: 'optimize',
      instruction: instruction.trim(),
    })
    applyOptimizeResult(res, 'optimize')
    optimizeDialogVisible.value = false
    await runPreflight()
    ElMessage.success('AI 已完成分镜文案优化，并重新预检')
  } catch (error) {
    optimizeError.value = error instanceof Error ? error.message : 'AI 优化失败'
  } finally {
    optimizing.value = false
  }
}

async function runAiFix(): Promise<void> {
  if (optimizing.value) return
  optimizing.value = true
  optimizeMode.value = 'fix'
  preflightError.value = ''
  try {
    const res = await optimizeVideoStoryboard({
      storyboard: buildStoryboard(),
      mode: 'fix',
    })
    applyOptimizeResult(res, 'fix')
    await runPreflight()
    if (res.compliance_after === 0) ElMessage.success('AI 已一键修复文案与合规问题，并重新预检')
    else ElMessage.warning(`已重写文案，但仍有 ${res.compliance_after} 处合规命中，请检查`)
  } catch (error) {
    preflightError.value = error instanceof Error ? error.message : 'AI 一键修复失败'
  } finally {
    optimizing.value = false
  }
}

/* ---------------- 拍摄脚本 / 素材粗剪 / 质量检测 ---------------- */
const autoEditDialogVisible = computed({
  get: () => activeTool.value === 'autoedit',
  set: (value: boolean) => {
    if (value) activeTool.value = 'autoedit'
    else if (activeTool.value === 'autoedit') activeTool.value = 'studio'
  },
})
const autoEditLoading = ref(false)
const autoEditError = ref('')
const autoEditMaterials = ref<string[]>([])
const autoEditMaterialKeyword = ref('')
const autoEditTransition = ref<'fade' | 'none'>('fade')
const autoEditSourceVolume = ref<number | null>(null)
const autoEditBrandId = ref('auto')
const autoEditVoice = ref('auto')
const autoEditBgm = ref('auto')
const autoEditAutoRender = ref(false)

const qualityDialogVisible = computed({
  get: () => activeTool.value === 'quality',
  set: (value: boolean) => {
    if (value) activeTool.value = 'quality'
    else if (activeTool.value === 'quality') activeTool.value = 'studio'
  },
})
const qualityLoading = ref(false)
const qualityError = ref('')
const qualityReport = ref<VideoQualityResult | null>(null)
const qualityMode = ref<'storyboard' | 'rendered'>('storyboard')

const autoEditCandidateAssets = computed(() => {
  const key = autoEditMaterialKeyword.value.trim().toLowerCase()
  return videoAssets.value.filter((item) => !key || item.name.toLowerCase().includes(key))
})
const currentQuality = computed<VideoQualityResult | null>(
  () => preflight.value?.quality || null,
)
const qualityMetricChips = computed<string[]>(() => {
  const metrics = qualityReport.value?.metrics || {}
  const chips: string[] = []
  if (metrics.width && metrics.height) chips.push(`实测 ${metrics.width}×${metrics.height}`)
  if (metrics.duration != null) chips.push(`实测时长 ${Number(metrics.duration).toFixed(1)}s`)
  if (metrics.total_duration != null) chips.push(`脚本时长 ${Number(metrics.total_duration).toFixed(1)}s`)
  if (metrics.scenes != null) chips.push(`${metrics.scenes} 镜`)
  if (metrics.shot_count != null) chips.push(`实测 ${metrics.shot_count} 镜`)
  if (metrics.avg_shot != null) chips.push(`平均单镜 ${Number(metrics.avg_shot).toFixed(1)}s`)
  if (metrics.hook_seconds != null) chips.push(`首镜 ${Number(metrics.hook_seconds).toFixed(1)}s`)
  if (metrics.footage_ratio != null) chips.push(`实拍占比 ${Math.round(Number(metrics.footage_ratio) * 100)}%`)
  if (metrics.voiceover_coverage != null) {
    chips.push(`口播覆盖 ${Math.round(Number(metrics.voiceover_coverage) * 100)}%`)
  }
  if (metrics.compliance_hits != null) chips.push(`合规命中 ${metrics.compliance_hits}`)
  if (metrics.fps) chips.push(`${Number(metrics.fps).toFixed(0)}fps`)
  return chips
})
const renderedPreviewFile = computed(() => {
  const item = renderResult.value?.items?.find((entry) => entry.ok && entry.file)
  return item?.file || ''
})
const scriptCompleteness = computed(() => {
  const fields = [
    editor.script.theme,
    editor.script.goal,
    editor.script.audience,
    editor.script.sellingPoints,
    editor.script.hook,
    editor.script.cta,
    editor.script.shootingNotes,
  ]
  const filled = fields.filter((item) => item.trim()).length
  const sceneFilled = editor.scenes.filter(
    (scene) => scene.shotType.trim() && scene.cameraMove.trim() && scene.visual.trim(),
  ).length
  return { filled, total: fields.length, sceneFilled, sceneTotal: editor.scenes.length }
})

function qualityGradeClass(grade: string): string {
  if (grade === 'A') return 'good'
  if (grade === 'B') return 'ok'
  if (grade === 'C') return 'warn'
  return 'bad'
}

function qualitySeverityLabel(severity: string): string {
  return { error: '阻断', warn: '建议改', info: '可优化' }[severity] || severity
}

function shootingScriptMarkdown(): string {
  const script = editor.script
  const lines = [
    `# 拍摄脚本：${editor.name.trim() || '未命名分镜'}`,
    '',
    `- 主题：${script.theme.trim() || '（未填写）'}`,
    `- 目标：${script.goal.trim() || '（未填写）'}`,
    `- 人群：${script.audience.trim() || '（未填写）'}`,
    `- 核心卖点：${script.sellingPoints.trim() || '（未填写）'}`,
    `- 开头钩子：${script.hook.trim() || '（未填写）'}`,
    `- 行动引导：${script.cta.trim() || '（未填写）'}`,
    `- 拍摄注意：${script.shootingNotes.trim() || '（未填写）'}`,
    '',
    '| 镜号 | 时长 | 景别 | 运镜 | 画面内容 | 动作 | 口播 | 字幕 | 素材建议 |',
    '| --- | --- | --- | --- | --- | --- | --- | --- | --- |',
  ]
  editor.scenes.forEach((scene, index) => {
    const cells = [
      String(index + 1),
      `${Number(scene.duration || 0).toFixed(1)}s`,
      scene.shotType || '—',
      scene.cameraMove || '—',
      scene.visual || '—',
      scene.action || '—',
      scene.voiceover || '—',
      scene.subtitle || '—',
      scene.materialHint || '—',
    ].map((cell) => cell.replace(/\|/g, '/').replace(/\n/g, ' '))
    lines.push(`| ${cells.join(' | ')} |`)
  })
  return lines.join('\n')
}

async function copyShootingScript(): Promise<void> {
  try {
    await navigator.clipboard.writeText(shootingScriptMarkdown())
    ElMessage.success('拍摄脚本已复制（含景别、运镜、画面、动作、口播与素材建议）')
  } catch {
    ElMessage.warning('浏览器未允许写入剪贴板，请手动复制脚本内容')
  }
}

async function openAutoEditDialog(): Promise<void> {
  autoEditError.value = ''
  autoEditDialogVisible.value = true
  await refreshAssets(true)
  const existing = editor.scenes
    .filter((scene) => scene.bgType === 'video' && scene.video.trim())
    .map((scene) => scene.video.trim())
  const available = videoAssets.value.map((item) => item.name)
  const initial = existing.filter((name) => available.includes(name))
  autoEditMaterials.value = initial.length ? initial : available
  autoEditMaterialKeyword.value = ''
  if (
    autoEditBrandId.value !== 'auto' &&
    autoEditBrandId.value !== 'none' &&
    !brandPresets.value.some((item) => item.id === autoEditBrandId.value)
  ) {
    autoEditBrandId.value = 'auto'
  }
}

function allAutoEditMaterialsSelected(): boolean {
  const names = autoEditCandidateAssets.value.map((item) => item.name)
  return names.length > 0 && names.every((name) => autoEditMaterials.value.includes(name))
}

function toggleAllAutoEditMaterials(): void {
  const names = autoEditCandidateAssets.value.map((item) => item.name)
  if (allAutoEditMaterialsSelected()) {
    autoEditMaterials.value = autoEditMaterials.value.filter((name) => !names.includes(name))
  } else {
    autoEditMaterials.value = Array.from(new Set([...autoEditMaterials.value, ...names]))
  }
}

async function runAutoEdit(): Promise<void> {
  if (autoEditLoading.value) return
  if (!autoEditMaterials.value.length) {
    autoEditError.value = '请至少选择一条视频素材；素材库为空时请先在「素材库」上传公司自拍视频'
    return
  }
  if (!editor.scenes.length) {
    autoEditError.value = '当前没有脚本/分镜镜头，请先生成分镜或新建镜头'
    return
  }
  autoEditLoading.value = true
  autoEditError.value = ''
  try {
    const res = await autoEditVideo({
      storyboard: buildStoryboard(),
      materials: autoEditMaterials.value,
      platform: platformId.value || 'douyin',
      transition: autoEditTransition.value,
      source_volume: autoEditSourceVolume.value,
      brand_id: autoEditBrandId.value,
      voice: autoEditVoice.value || 'auto',
      bgm: autoEditBgm.value || 'auto',
      auto_render: autoEditAutoRender.value,
    })
    applyEditor(fromStoryboard(res.storyboard))
    revisionContext.value = null
    currentTemplate.value = ''
    assetDir.value = ''
    brandPresetIdReset()
    renderResult.value = res.job || null
    renderError.value = res.error || ''
    preflight.value = res.preflight || null
    preflightDirty.value = false
    void nextTick(() => {
      preflightDirty.value = false
    })
    aiNoticeTitle.value = res.job?.ok ? '按脚本粗剪并渲染完成' : '按脚本粗剪结果'
    const icons: Record<string, string> = { done: '✓', skipped: '·', failed: '!' }
    const lines: string[] = []
    for (const step of res.steps || []) {
      lines.push(`${icons[step.status] || '·'} ${step.name}：${step.detail}`)
    }
    for (const item of res.plan || []) {
      lines.push(
        `第 ${item.scene} 镜 ← ${item.material}（起点 ${item.trim_start}s · ${item.speed}× · 原声 ${Math.round(item.source_volume * 100)}%${item.reused ? ' · 复用' : ''}）`,
      )
    }
    for (const tip of res.suggestions || []) {
      if (tip && !lines.includes(tip)) lines.push(tip)
    }
    aiNotice.value = lines.slice(0, 18)
    autoEditDialogVisible.value = false
    if (res.job?.ok) {
      ElMessage.success(`粗剪并渲染完成：${res.job.job_id}，已载入编辑器与质量报告`)
    } else if (res.ok) {
      ElMessage.success('已按脚本从自拍素材完成粗剪，可继续微调后渲染')
    } else {
      ElMessage.warning(res.error || '粗剪已完成，但自动渲染未通过，请查看提示')
    }
  } catch (error) {
    autoEditError.value = error instanceof Error ? error.message : '按脚本粗剪失败'
  } finally {
    autoEditLoading.value = false
  }
}

async function fetchQualityReport(mode: 'storyboard' | 'rendered' = qualityMode.value): Promise<void> {
  qualityMode.value = mode
  qualityError.value = ''
  qualityLoading.value = true
  try {
    if (mode === 'storyboard') {
      if (preflight.value?.quality && !preflightDirty.value) {
        qualityReport.value = preflight.value.quality
        return
      }
      qualityReport.value = await qualityCheckVideo({
        storyboard: buildStoryboard(),
        asset_dir: assetDir.value,
        platform: platformId.value,
      })
    } else {
      const jobId = renderResult.value?.job_id || ''
      if (!jobId) {
        qualityError.value = '还没有可检测的成片，请先点击「渲染成片」'
        qualityReport.value = null
        return
      }
      qualityReport.value = await qualityCheckVideo({
        job_id: jobId,
        file: renderedPreviewFile.value,
        platform: platformId.value,
      })
    }
  } catch (error) {
    qualityError.value = error instanceof Error ? error.message : '质量检测失败'
    if (mode === 'storyboard') qualityReport.value = null
  } finally {
    qualityLoading.value = false
  }
}

async function openQualityDialog(): Promise<void> {
  qualityError.value = ''
  if (preflight.value?.quality) {
    qualityReport.value = preflight.value.quality
    qualityMode.value = 'storyboard'
  } else if (renderResult.value?.job_id) {
    qualityMode.value = 'rendered'
  } else {
    qualityMode.value = 'storyboard'
  }
  qualityDialogVisible.value = true
  if (!qualityReport.value) await fetchQualityReport(qualityMode.value)
}

async function openRenderedQuality(): Promise<void> {
  qualityReport.value = null
  qualityMode.value = 'rendered'
  qualityDialogVisible.value = true
  await fetchQualityReport('rendered')
}

async function switchQualityMode(mode: 'storyboard' | 'rendered'): Promise<void> {
  if (qualityMode.value === mode && qualityReport.value) return
  qualityReport.value = null
  await fetchQualityReport(mode)
}

async function runAiGenerate(): Promise<void> {
  if (aiGenerating.value) return
  if (!aiForm.product.trim()) {
    aiError.value = '请填写商品 / 项目名称'
    return
  }
  if (!aiForm.sellingPoints.trim()) {
    aiError.value = '请至少填写 1 条核心卖点'
    return
  }
  normalizeAiDuration()
  aiGenerating.value = true
  aiError.value = ''
  try {
    const res = await generateVideoStoryboard({
      product: aiForm.product.trim(),
      brand_name: aiForm.brandName.trim(),
      selling_points: aiForm.sellingPoints.trim(),
      audience: aiForm.audience.trim(),
      platform: aiForm.platform,
      aspect: aiForm.aspect,
      duration: aiForm.duration,
      scene_count: aiForm.sceneCount,
      tone: aiForm.tone,
      offer: aiForm.offer.trim(),
      cta: aiForm.cta.trim(),
      extra: aiForm.extra.trim(),
    })
    applyEditor(fromStoryboard(res.storyboard))
    revisionContext.value = null
    currentTemplate.value = ''
    assetDir.value = ''
    brandPresetIdReset()
    aiDialogVisible.value = false
    aiNoticeTitle.value = 'AI 分镜已载入'
    aiNotice.value = res.suggestions || []
    await runPreflight()
    if (res.compliance.total > 0) {
      ElMessage.warning(
        `已生成 ${res.scene_count} 镜分镜，检测到 ${res.compliance.total} 处广告法高风险词，请先修改或跑投放预检`,
      )
    } else {
      ElMessage.success(`AI 已生成 ${res.scene_count} 镜分镜（${res.total_duration}s），已载入编辑器`)
    }
  } catch (error) {
    aiError.value = error instanceof Error ? error.message : 'AI 生成分镜失败'
  } finally {
    aiGenerating.value = false
  }
}

function brandPresetIdReset(): void {
  editor.brand.presetId = ''
}

/* ---------------- 审片与版本（历史任务 / 版本对比 / 审片分享 / 投放数据 / 投放复盘） ---------------- */
type HistoryTab = 'compare' | 'review' | 'performance' | 'insights'

const historyVisible = computed({
  get: () => activeTool.value === 'history',
  set: (value: boolean) => {
    if (value) activeTool.value = 'history'
    else if (activeTool.value === 'history') activeTool.value = 'studio'
  },
})
const historyTab = ref<HistoryTab>('compare')
const jobs = ref<VideoRenderJobSummary[]>([])
const jobsLoading = ref(false)
const jobsError = ref('')

const baseJobId = ref('')
const targetJobId = ref('')
const selectedJobId = ref('')
const selectedJobDetail = ref<VideoRenderJobResult | null>(null)
const jobDetailLoading = ref(false)

const compareLoading = ref(false)
const compareError = ref('')
const compareResult = ref<VideoCompareResult | null>(null)
let compareSeq = 0

const reviewShares = ref<VideoReviewShare[]>([])
const reviewsLoading = ref(false)
const reviewsError = ref('')
const reviewCreating = ref(false)
const reviewFormError = ref('')
const reviewJustCreated = ref<VideoReviewShare | null>(null)
const copiedToken = ref('')
const reviewForm = reactive({
  title: '',
  note: '',
  expires_days: 7,
  password: '',
})
let reviewSeq = 0
let copyTimer: number | undefined
let detailSeq = 0
const historyPreferredJobId = ref('')

const performanceList = ref<VideoPerformanceList | null>(null)
const performanceLoading = ref(false)
const performanceError = ref('')
const perfSaving = ref(false)
const perfFormError = ref('')
const perfDeletingId = ref('')
const perfFile = ref('')
let perfSeq = 0
const insights = ref<VideoPerformanceInsights | null>(null)
const insightsLoading = ref(false)
const insightsError = ref('')
let insightsSeq = 0
const revisionLoadingToken = ref('')
const perfForm = reactive({
  platform: 'douyin',
  date_start: '' as string | null,
  date_end: '' as string | null,
  impressions: 0,
  clicks: 0,
  conversions: 0,
  spend: 0,
  revenue: 0,
  note: '',
})

/* 投放数据联动：成片 ↔ 创意绑定 + 从 ad_stat 拉取 + 粘贴报表 */
const perfLink = ref<PerformanceLink | null>(null)
const perfLinkLoading = ref(false)
const perfCreativeKeyword = ref('')
const perfCreativeOptions = ref<CreativeOption[]>([])
const perfCreativeSearching = ref(false)
const perfFetchLoading = ref(false)
const pasteVisible = ref(false)
const pasteText = ref('')
const pasteLoading = ref(false)

async function loadPerfLink(): Promise<void> {
  perfLink.value = null
  if (!selectedJobId.value || !perfFile.value) return
  perfLinkLoading.value = true
  try {
    perfLink.value = await getPerformanceLink(selectedJobId.value, perfFile.value)
  } catch {
    perfLink.value = null
  } finally {
    perfLinkLoading.value = false
  }
}

let perfCreativeTimer: number | undefined
function onPerfCreativeSearch(query: string): void {
  perfCreativeKeyword.value = query
  window.clearTimeout(perfCreativeTimer)
  perfCreativeTimer = window.setTimeout(() => {
    perfCreativeSearching.value = true
    searchCreatives(query.trim(), 20)
      .then((items) => {
        perfCreativeOptions.value = items
      })
      .catch(() => {
        perfCreativeOptions.value = []
      })
      .finally(() => {
        perfCreativeSearching.value = false
      })
  }, 300)
}

async function onPerfCreativeSelect(creativeId: number | null): Promise<void> {
  if (!selectedJobId.value || !perfFile.value) return
  const option = perfCreativeOptions.value.find((item) => item.creative_id === creativeId)
  try {
    perfLink.value = await bindPerformanceCreative(
      selectedJobId.value,
      perfFile.value,
      creativeId,
      option?.title || perfCreativeKeyword.value || '',
    )
    ElMessage.success(creativeId ? '已关联投放创意' : '已解除关联')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '关联失败')
  }
}

/** 从投放数据（ad_stat）按绑定创意聚合窗口指标，自动回填表单 */
async function fetchFromPerformance(): Promise<void> {
  const creativeId = perfLink.value?.creative_id
  if (!creativeId) {
    ElMessage.info('请先关联投放创意，再从投放数据拉取')
    return
  }
  if (!perfForm.date_start || !perfForm.date_end) {
    ElMessage.info('请先选择开始与结束日期')
    return
  }
  perfFetchLoading.value = true
  perfFormError.value = ''
  try {
    const res = await fetchPerformanceData(
      creativeId,
      String(perfForm.date_start),
      String(perfForm.date_end),
    )
    if (!res.ok) {
      ElMessage.warning(res.reason || '窗口内没有投放数据')
      return
    }
    perfForm.impressions = res.metrics.impression
    perfForm.clicks = res.metrics.click
    perfForm.conversions = res.metrics.conversion
    perfForm.spend = res.metrics.cost
    perfForm.revenue = res.metrics.revenue
    ElMessage.success(
      `已按创意「${perfLink.value?.creative_title || creativeId}」聚合 ${res.date_start} ~ ${res.date_end} 的投放数据`,
    )
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '拉取投放数据失败')
  } finally {
    perfFetchLoading.value = false
  }
}

/** 粘贴平台报表片段（CSV/TSV）解析后自动填表 */
async function applyPastedRow(): Promise<void> {
  if (!pasteText.value.trim() || pasteLoading.value) return
  pasteLoading.value = true
  try {
    const res = await parsePerformanceRow(pasteText.value)
    perfForm.impressions = res.metrics.impressions
    perfForm.clicks = res.metrics.clicks
    perfForm.conversions = res.metrics.conversions
    perfForm.spend = res.metrics.spend
    perfForm.revenue = res.metrics.revenue
    if (res.date_start) perfForm.date_start = res.date_start
    if (res.date_end) perfForm.date_end = res.date_end
    ElMessage.success(`已解析 ${res.rows} 行报表数据并填入表单`)
    pasteVisible.value = false
    pasteText.value = ''
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '解析失败')
  } finally {
    pasteLoading.value = false
  }
}

const perfPlatforms = [
  { value: 'douyin', label: '抖音 / 巨量引擎' },
  { value: 'qianchuan', label: '巨量千川' },
  { value: 'tencent', label: '腾讯广告' },
  { value: 'kuaishou', label: '快手磁力引擎' },
  { value: 'generic', label: '其他 / 通用' },
]

const jobItems = computed(() =>
  (selectedJobDetail.value?.items || []).filter((item) => Boolean(item.file)),
)

const perfNumbersValid = computed(() => {
  const impressions = Number(perfForm.impressions) || 0
  const clicks = Number(perfForm.clicks) || 0
  const conversions = Number(perfForm.conversions) || 0
  return clicks <= impressions && conversions <= clicks
})

const perfPreview = computed(() => {
  const impressions = Number(perfForm.impressions) || 0
  const clicks = Number(perfForm.clicks) || 0
  const conversions = Number(perfForm.conversions) || 0
  const spend = Number(perfForm.spend) || 0
  const revenue = Number(perfForm.revenue) || 0
  return {
    ctr: impressions ? clicks / impressions : 0,
    cvr: clicks ? conversions / clicks : 0,
    cpc: clicks ? spend / clicks : 0,
    cpa: conversions ? spend / conversions : null,
    roi: spend ? revenue / spend : 0,
    cpm: impressions ? (spend / impressions) * 1000 : 0,
  }
})

const perfPreviewCards = computed(() => [
  { label: 'CTR', value: fmtPct(perfPreview.value.ctr) },
  { label: 'CVR', value: fmtPct(perfPreview.value.cvr) },
  { label: 'CPC', value: fmtMoney(perfPreview.value.cpc) },
  { label: 'CPA', value: perfPreview.value.cpa === null ? '—' : fmtMoney(perfPreview.value.cpa) },
  { label: 'ROI', value: Number(perfPreview.value.roi).toFixed(2) },
  { label: 'CPM', value: fmtMoney(perfPreview.value.cpm) },
])

const performanceSummaryCards = computed(() => {
  const summary = performanceList.value?.summary
  if (!summary || !performanceList.value?.items.length) return []
  return [
    { label: '总曝光', value: fmtInt(summary.impressions) },
    { label: '总点击', value: fmtInt(summary.clicks) },
    { label: 'CTR', value: fmtPct(summary.ctr) },
    { label: 'CVR', value: fmtPct(summary.cvr) },
    { label: '总消耗', value: fmtMoney(summary.spend) },
    { label: '总成交', value: fmtMoney(summary.revenue) },
    { label: 'CPC', value: fmtMoney(summary.cpc) },
    { label: 'CPA', value: summary.cpa === null ? '—' : fmtMoney(summary.cpa) },
    { label: 'ROI', value: Number(summary.roi || 0).toFixed(2) },
  ]
})

function fmtDateTime(value: string | undefined): string {
  return value ? String(value).replace('T', ' ').slice(0, 16) : '—'
}

function fmtInt(value: number | undefined): string {
  return Math.round(Number(value || 0)).toLocaleString('zh-CN')
}

function fmtMoney(value: number | undefined): string {
  return `¥${Number(value || 0).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`
}

function fmtPct(value: number | undefined): string {
  return `${(Number(value || 0) * 100).toFixed(2)}%`
}

function platformLabel(value: string): string {
  return perfPlatforms.find((item) => item.value === value)?.label || value || '其他'
}

function jobLabel(job: VideoRenderJobSummary): string {
  const first = job.items[0]
  const name = first?.name || job.job_id
  const time = fmtDateTime(job.created_at)
  return `${time} · ${name}（${job.summary?.ok ?? 0}/${job.summary?.total ?? job.items.length} 条）`
}

function reviewLink(share: Pick<VideoReviewShare, 'token'>): string {
  return `${window.location.origin}/review/${encodeURIComponent(share.token)}`
}

function changeScope(change: VideoCompareChange): string {
  if (change.scope === 'item') return '成片'
  if (change.scope === 'render') return '成片参数'
  if (change.scope === 'storyboard') return '分镜设置'
  if (change.scope === 'scene') return `镜 ${change.scene ?? '?'}`
  return change.scope
}

function formatChangeValue(change: VideoCompareChange, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (change.field === 'size_bytes' && typeof value === 'number') {
    return `${(value / 1024 / 1024).toFixed(2)} MB`
  }
  if (['target_duration', 'total_duration', 'duration'].includes(change.field) && typeof value === 'number') {
    return `${value.toFixed(2)}s`
  }
  if (typeof value === 'number') {
    return Number.isInteger(value) ? value.toLocaleString('zh-CN') : value.toFixed(2)
  }
  return String(value)
}

function perfLine(perf: VideoPerformanceItem): string {
  const m = perf.metrics
  const cpa = m.cpa === null || m.cpa === undefined ? '—' : fmtMoney(m.cpa)
  return `ROI ${Number(m.roi || 0).toFixed(2)} · CTR ${fmtPct(m.ctr)} · CVR ${fmtPct(m.cvr)} · CPA ${cpa} · 消耗 ${fmtMoney(m.spend)}`
}

function perfLineSub(perf: VideoPerformanceItem): string {
  const m = perf.metrics
  return `${fmtInt(m.impressions)} 曝光 / ${fmtInt(m.clicks)} 点击 / ${fmtInt(m.conversions)} 转化 / 成交 ${fmtMoney(m.revenue)}`
}

function perfDeltaText(delta: Record<string, number>): string {
  const labels: Record<string, string> = {
    roi: 'ROI',
    ctr: 'CTR',
    cvr: 'CVR',
    cpa: 'CPA',
    cpc: 'CPC',
    cpm: 'CPM',
  }
  const parts: string[] = []
  for (const key of ['roi', 'ctr', 'cvr', 'cpa', 'cpc', 'cpm']) {
    const value = delta[key]
    if (typeof value !== 'number' || !Number.isFinite(value)) continue
    const sign = value > 0 ? '+' : ''
    if (key === 'roi') parts.push(`ROI ${sign}${value.toFixed(2)}`)
    else if (key === 'ctr' || key === 'cvr') parts.push(`${labels[key]} ${sign}${(value * 100).toFixed(2)}pp`)
    else parts.push(`${labels[key]} ${sign}${fmtMoney(value)}`.replace('¥-', '-¥'))
  }
  return parts.join(' · ')
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    /* 兜底方案 */
  }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.top = '-9999px'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}

async function copyText(text: string, tokenKey: string): Promise<void> {
  const ok = await writeClipboard(text)
  if (!ok) {
    ElMessage.warning('复制失败，请手动选择链接复制')
    return
  }
  copiedToken.value = tokenKey
  if (copyTimer) window.clearTimeout(copyTimer)
  copyTimer = window.setTimeout(() => {
    if (copiedToken.value === tokenKey) copiedToken.value = ''
  }, 2000)
}

function openReviewLink(token: string): void {
  window.open(`${window.location.origin}/review/${encodeURIComponent(token)}`, '_blank', 'noopener,noreferrer')
}

function ensureJobSelections(): void {
  const ids = jobs.value.map((job) => job.job_id)
  if (!ids.length) {
    selectedJobId.value = ''
    baseJobId.value = ''
    targetJobId.value = ''
    return
  }
  if (!selectedJobId.value || !ids.includes(selectedJobId.value)) {
    const preferred = renderResult.value?.job_id || ''
    selectedJobId.value = ids.includes(preferred) ? preferred : ids[0]
  }
  if (!targetJobId.value || !ids.includes(targetJobId.value)) targetJobId.value = selectedJobId.value
  if (!baseJobId.value || !ids.includes(baseJobId.value)) {
    baseJobId.value = ids.find((id) => id !== targetJobId.value) || targetJobId.value
  }
}

async function loadJobsList(silent = false): Promise<void> {
  if (!silent) jobsLoading.value = true
  jobsError.value = ''
  try {
    const res = await listVideoRenderJobs(50)
    jobs.value = res.items
    ensureJobSelections()
  } catch (error) {
    jobsError.value = error instanceof Error ? error.message : '历史任务加载失败'
  } finally {
    jobsLoading.value = false
  }
}

async function loadSelectedJobDetail(): Promise<void> {
  const jobId = selectedJobId.value
  if (!jobId) {
    selectedJobDetail.value = null
    return
  }
  const seq = ++detailSeq
  jobDetailLoading.value = true
  try {
    const res = await getVideoRenderJob(jobId)
    if (seq === detailSeq) selectedJobDetail.value = res
  } catch (error) {
    if (seq === detailSeq) {
      selectedJobDetail.value = null
      ElMessage.error(error instanceof Error ? error.message : '渲染任务详情加载失败')
    }
  } finally {
    if (seq === detailSeq) jobDetailLoading.value = false
  }
}

async function loadReviewShares(jobId: string): Promise<void> {
  const seq = ++reviewSeq
  reviewsError.value = ''
  reviewsLoading.value = true
  try {
    const res = await listVideoReviewShares(jobId)
    if (seq === reviewSeq) reviewShares.value = res.items
  } catch (error) {
    if (seq === reviewSeq) reviewsError.value = error instanceof Error ? error.message : '审片链接加载失败'
  } finally {
    if (seq === reviewSeq) reviewsLoading.value = false
  }
}

async function loadPerformance(jobId: string): Promise<void> {
  const seq = ++perfSeq
  performanceError.value = ''
  performanceLoading.value = true
  try {
    const res = await listVideoPerformance(jobId)
    if (seq === perfSeq) performanceList.value = res
  } catch (error) {
    if (seq === perfSeq) performanceError.value = error instanceof Error ? error.message : '投放数据加载失败'
  } finally {
    if (seq === perfSeq) performanceLoading.value = false
  }
}

async function loadInsights(silent = false): Promise<void> {
  const seq = ++insightsSeq
  insightsError.value = ''
  insightsLoading.value = true
  try {
    const res = await getVideoPerformanceInsights()
    if (seq === insightsSeq) insights.value = res
  } catch (error) {
    if (seq === insightsSeq) {
      insightsError.value = error instanceof Error ? error.message : '投放复盘加载失败'
      if (!silent) ElMessage.error(insightsError.value)
    }
  } finally {
    if (seq === insightsSeq) insightsLoading.value = false
  }
}

watch(historyTab, (tab) => {
  if (tab === 'insights' && historyVisible.value) void loadInsights(true)
})
const bestInsight = computed(() => insights.value?.top?.[0] || null)
const worstInsight = computed(() => insights.value?.bottom?.[0] || null)

function insightLevelLabel(level: string): string {
  const labels: Record<string, string> = { good: '亮点', warn: '待优化', danger: '风险', info: '提示' }
  return labels[level] || '提示'
}

function insightLevelType(level: string): 'success' | 'warning' | 'danger' | 'info' {
  if (level === 'good') return 'success'
  if (level === 'warn') return 'warning'
  if (level === 'danger') return 'danger'
  return 'info'
}

async function loadRevisionFromShare(share: VideoReviewShare): Promise<void> {
  if (revisionLoadingToken.value) return
  revisionLoadingToken.value = share.token
  try {
    const res = await getVideoJobStoryboard(share.job_id)
    const rawScenes = Array.isArray(res.storyboard?.scenes) ? res.storyboard.scenes : []
    if (!rawScenes.length) {
      ElMessage.warning('该渲染任务没有可还原的分镜')
      return
    }
    applyEditor(fromStoryboard(res.storyboard))
    revisionContext.value = {
      jobId: res.job_id,
      file: res.file,
      shareTitle: share.title,
      fromSidecar: res.from_sidecar,
      feedback: (share.feedback || []).slice(0, 6).map((fb) => ({
        reviewer: fb.reviewer || '评审人',
        decision_label: fb.decision_label || fb.decision || '评论',
        comment: fb.comment || '',
      })),
    }
    currentTemplate.value = ''
    assetDir.value = ''
    historyVisible.value = false
    if (!res.from_sidecar) {
      ElMessage.warning('已载入修订分镜；旧任务缺少原始素材路径，背景已用占位纯色还原，请检查后重新渲染')
    } else {
      ElMessage.success('已载入源分镜，按审片意见修改后可直接重新渲染')
    }
    window.scrollTo({ top: 0, behavior: 'smooth' })
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '载入修订分镜失败')
  } finally {
    revisionLoadingToken.value = ''
  }
}

function insightsReportText(): string {
  const data = insights.value
  if (!data) return ''
  const summary = data.summary
  const lines = [
    '# 视频投放复盘报告',
    '',
    `生成时间：${fmtDateTime(data.generated_at)}`,
    '',
    '## 总览',
    '',
    `- 成片数：${summary.count}`,
    `- 总消耗：${fmtMoney(summary.spend)} · 总成交：${fmtMoney(summary.revenue)} · ROI：${Number(summary.roi || 0).toFixed(2)}`,
    `- 总曝光：${fmtInt(summary.impressions)} · 总点击：${fmtInt(summary.clicks)} · 总转化：${fmtInt(summary.conversions)}`,
    `- CTR：${fmtPct(summary.ctr)} · CVR：${fmtPct(summary.cvr)} · CPC：${fmtMoney(summary.cpc)} · CPA：${summary.cpa === null ? '—' : fmtMoney(summary.cpa)} · CPM：${fmtMoney(summary.cpm)}`,
    '',
    '## 成片排名',
    '',
  ]
  for (const rec of data.ranking) {
    lines.push(
      `${rec.rank}. ${rec.name || rec.file}（${rec.platform_label || rec.platform} · ${rec.aspect}）— ${perfLine(rec)}`,
    )
  }
  if (data.suggestions.length) {
    lines.push('', '## 复盘建议', '')
    for (const item of data.suggestions) {
      lines.push(`- 【${insightLevelLabel(item.level)}】${item.title}：${item.detail}`)
    }
  }
  if (data.platforms.length) {
    lines.push('', '## 平台分组', '')
    for (const row of data.platforms) {
      lines.push(
        `- ${row.label}（${row.count} 条）：ROI ${Number(row.metrics.roi || 0).toFixed(2)}，CTR ${fmtPct(row.metrics.ctr)}，消耗 ${fmtMoney(row.metrics.spend)}，成交 ${fmtMoney(row.metrics.revenue)}`,
      )
    }
  }
  if (data.aspects.length) {
    lines.push('', '## 画幅分组', '')
    for (const row of data.aspects) {
      lines.push(
        `- ${row.label}（${row.count} 条）：ROI ${Number(row.metrics.roi || 0).toFixed(2)}，CTR ${fmtPct(row.metrics.ctr)}，消耗 ${fmtMoney(row.metrics.spend)}，成交 ${fmtMoney(row.metrics.revenue)}`,
      )
    }
  }
  return lines.join('\n')
}

async function copyInsightsReport(): Promise<void> {
  const text = insightsReportText()
  if (!text) return
  const ok = await writeClipboard(text)
  if (ok) ElMessage.success('复盘报告已复制到剪贴板')
  else ElMessage.warning('复制失败，请检查浏览器剪贴板权限')
}

function resetPerfForm(): void {
  perfForm.platform = 'douyin'
  perfForm.date_start = ''
  perfForm.date_end = ''
  perfForm.impressions = 0
  perfForm.clicks = 0
  perfForm.conversions = 0
  perfForm.spend = 0
  perfForm.revenue = 0
  perfForm.note = ''
}

function fillPerfForm(rec: VideoPerformanceItem): void {
  perfForm.platform = rec.platform || 'douyin'
  perfForm.date_start = rec.date_start || ''
  perfForm.date_end = rec.date_end || ''
  perfForm.impressions = rec.metrics.impressions || 0
  perfForm.clicks = rec.metrics.clicks || 0
  perfForm.conversions = rec.metrics.conversions || 0
  perfForm.spend = rec.metrics.spend || 0
  perfForm.revenue = rec.metrics.revenue || 0
  perfForm.note = rec.note || ''
}

function syncPerfFormForFile(): void {
  const items = jobItems.value
  if (!items.some((item) => item.file === perfFile.value)) {
    perfFile.value = items[0]?.file || ''
  }
  const existing = (performanceList.value?.items || []).find(
    (item) => item.job_id === selectedJobId.value && item.file === perfFile.value,
  )
  if (existing) fillPerfForm(existing)
  else resetPerfForm()
}

function onPerfFileChange(): void {
  perfFormError.value = ''
  const existing = (performanceList.value?.items || []).find(
    (item) => item.job_id === selectedJobId.value && item.file === perfFile.value,
  )
  if (existing) fillPerfForm(existing)
  else resetPerfForm()
  void loadPerfLink()
}

async function onSelectedJobChange(): Promise<void> {
  reviewJustCreated.value = null
  reviewFormError.value = ''
  perfFormError.value = ''
  performanceError.value = ''
  reviewsError.value = ''
  if (!selectedJobId.value) {
    selectedJobDetail.value = null
    reviewShares.value = []
    performanceList.value = null
    return
  }
  await Promise.all([
    loadSelectedJobDetail(),
    loadReviewShares(selectedJobId.value),
    loadPerformance(selectedJobId.value),
  ])
  syncPerfFormForFile()
}

async function refreshHistory(): Promise<void> {
  if (historyVisible.value) await loadJobsList()
}

async function bootstrapHistory(): Promise<void> {
  historyVisible.value = true
  compareError.value = ''
  compareResult.value = null
  jobsError.value = ''
  jobsLoading.value = true
  try {
    const res = await listVideoRenderJobs(50)
    jobs.value = res.items
  } catch (error) {
    jobsError.value = error instanceof Error ? error.message : '历史任务加载失败'
    jobsLoading.value = false
    return
  } finally {
    jobsLoading.value = false
  }
  if (!jobs.value.length) {
    selectedJobDetail.value = null
    reviewShares.value = []
    performanceList.value = null
    return
  }
  void loadInsights(true)
  const ids = jobs.value.map((job) => job.job_id)
  const preferred = historyPreferredJobId.value || renderResult.value?.job_id || ''
  selectedJobId.value = ids.includes(preferred)
    ? preferred
    : selectedJobId.value && ids.includes(selectedJobId.value)
      ? selectedJobId.value
      : ids[0]
  targetJobId.value = selectedJobId.value
  baseJobId.value = ids.find((id) => id !== targetJobId.value) || targetJobId.value
  await onSelectedJobChange()
  await loadCompare(true)
}

function openHistoryDialog(tab: HistoryTab = 'compare', preferJobId = ''): void {
  historyPreferredJobId.value = preferJobId
  historyTab.value = tab
  reviewJustCreated.value = null
  reviewFormError.value = ''
  perfFormError.value = ''
  void bootstrapHistory()
}

function onTargetJobChange(): void {
  compareResult.value = null
  compareError.value = ''
}

async function loadCompare(silent = false): Promise<void> {
  if (!baseJobId.value || !targetJobId.value) {
    if (!silent) compareError.value = '请先选择基准版本和对比版本'
    return
  }
  const seq = ++compareSeq
  compareLoading.value = true
  compareError.value = ''
  try {
    const res = await compareVideoRenderJobs(baseJobId.value, targetJobId.value)
    if (seq === compareSeq) compareResult.value = res
  } catch (error) {
    if (seq === compareSeq) {
      compareError.value = error instanceof Error ? error.message : '版本对比失败'
      if (silent) ElMessage.error(compareError.value)
    }
  } finally {
    if (seq === compareSeq) compareLoading.value = false
  }
}

async function runCompare(): Promise<void> {
  await loadCompare(false)
}

async function createReviewLink(): Promise<void> {
  if (!selectedJobId.value) {
    reviewFormError.value = '请先选择要审片的渲染任务'
    return
  }
  reviewCreating.value = true
  reviewFormError.value = ''
  try {
    const res = await createVideoReviewShare(selectedJobId.value, {
      title: reviewForm.title.trim(),
      note: reviewForm.note.trim(),
      expires_days: Number(reviewForm.expires_days) || 7,
      password: reviewForm.password.trim(),
    })
    reviewShares.value = [res.share, ...reviewShares.value.filter((item) => item.token !== res.share.token)]
    reviewJustCreated.value = res.share
    reviewForm.title = ''
    reviewForm.note = ''
    reviewForm.password = ''
    ElMessage.success('审片链接已生成')
  } catch (error) {
    reviewFormError.value = error instanceof Error ? error.message : '生成审片链接失败'
  } finally {
    reviewCreating.value = false
  }
}

async function revokeReviewLink(share: VideoReviewShare): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `撤销后评审人将无法再打开「${share.title}」，已提交的审片意见仍会保留。确定撤销？`,
      '撤销审片链接',
      { type: 'warning', confirmButtonText: '撤销', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await revokeVideoReviewShare(share.token)
    ElMessage.success('审片链接已撤销')
    await loadReviewShares(selectedJobId.value)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '撤销失败')
  }
}

async function savePerformance(): Promise<void> {
  perfFormError.value = ''
  if (!selectedJobId.value) {
    perfFormError.value = '请先选择渲染任务'
    return
  }
  if (!perfFile.value) {
    perfFormError.value = '请选择要关联的成片文件'
    return
  }
  if (!perfNumbersValid.value) {
    perfFormError.value = '点击次数不能大于曝光次数，转化数不能大于点击次数'
    return
  }
  perfSaving.value = true
  try {
    const res = await saveVideoPerformance({
      job_id: selectedJobId.value,
      file: perfFile.value,
      platform: perfForm.platform,
      date_start: perfForm.date_start || '',
      date_end: perfForm.date_end || '',
      note: (perfForm.note || '').trim(),
      impressions: Number(perfForm.impressions) || 0,
      clicks: Number(perfForm.clicks) || 0,
      conversions: Number(perfForm.conversions) || 0,
      spend: Number(perfForm.spend) || 0,
      revenue: Number(perfForm.revenue) || 0,
    })
    ElMessage.success(`投放数据已保存：ROI ${Number(res.item.metrics.roi || 0).toFixed(2)}`)
    await loadPerformance(selectedJobId.value)
    fillPerfForm(res.item)
    if (insights.value) void loadInsights(true)
    if (compareResult.value) void loadCompare(true)
  } catch (error) {
    perfFormError.value = error instanceof Error ? error.message : '保存投放数据失败'
  } finally {
    perfSaving.value = false
  }
}

async function removePerformance(rec: VideoPerformanceItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除「${rec.name || rec.file}」的投放数据？删除后会重新计算汇总指标。`,
      '删除投放数据',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  perfDeletingId.value = rec.id
  try {
    await deleteVideoPerformance(rec.id)
    ElMessage.success('投放数据已删除')
    await loadPerformance(selectedJobId.value)
    if (perfFile.value === rec.file) syncPerfFormForFile()
    if (insights.value) void loadInsights(true)
    if (compareResult.value) void loadCompare(true)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  } finally {
    perfDeletingId.value = ''
  }
}

/* ---------------- 模板批量生成 ---------------- */
const matrixVisible = computed({
  get: () => activeTool.value === 'matrix',
  set: (value: boolean) => {
    if (value) activeTool.value = 'matrix'
    else if (activeTool.value === 'matrix') activeTool.value = 'studio'
  },
})
const matrixTemplateName = ref('')
const matrixCsv = ref('')
const matrixAspects = ref<string[]>([])
const matrixRendering = ref(false)
const matrixError = ref('')
const matrixResult = ref<VideoRenderJobResult | null>(null)
const toolBusy = computed(
  () => aiGenerating.value || optimizing.value || autoEditLoading.value || matrixRendering.value,
)

function splitCsvLine(line: string, separator: string): string[] {
  const cells: string[] = []
  let current = ''
  let inQuotes = false
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index]
    if (char === '"') {
      if (inQuotes && line[index + 1] === '"') {
        current += '"'
        index += 1
      } else {
        inQuotes = !inQuotes
      }
      continue
    }
    if (char === separator && !inQuotes) {
      cells.push(current.trim())
      current = ''
      continue
    }
    current += char
  }
  cells.push(current.trim())
  return cells
}

const matrixParsed = computed(() => {
  const text = matrixCsv.value.trim()
  if (!text) return { headers: [] as string[], rows: [] as Array<Record<string, string>>, error: '' }
  const lines = text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
  if (lines.length < 2) {
    return { headers: [] as string[], rows: [] as Array<Record<string, string>>, error: '至少包含表头和 1 行数据' }
  }
  const separator = lines[0].includes('\t') ? '\t' : ','
  const headers = splitCsvLine(lines[0], separator).filter(Boolean)
  if (!headers.length) {
    return { headers: [] as string[], rows: [] as Array<Record<string, string>>, error: '表头不能为空' }
  }
  const rows: Array<Record<string, string>> = []
  for (let index = 1; index < lines.length; index += 1) {
    const values = splitCsvLine(lines[index], separator)
    const row: Record<string, string> = {}
    headers.forEach((header, column) => {
      row[header] = values[column] ?? ''
    })
    rows.push(row)
  }
  return { headers, rows, error: '' }
})

const matrixPlaceholders = computed(
  () => templates.value.find((item) => item.name === matrixTemplateName.value)?.placeholders || [],
)
const matrixTotal = computed(
  () => matrixParsed.value.rows.length * (matrixAspects.value.length || 1),
)

const SAMPLE_VALUES: Record<string, string[]> = {
  卖点: ['清爽控油 12 小时', '温和保湿不拔干'],
  标题: ['夏天出油到反光？', '换季脸干到起皮？'],
  副标题: ['3 秒看懂油皮救星', '一罐搞定全天保湿'],
  价格: ['59', '69'],
  品牌: ['清透研究所', '清透研究所'],
  人物: ['达人小美', '达人阿泽'],
  场景: ['通勤', '居家'],
}

function placeholderHeader(): string[] {
  return matrixPlaceholders.value.length ? matrixPlaceholders.value : ['卖点', '价格']
}

function fillMatrixCsv(): void {
  const headers = placeholderHeader()
  const lines = [headers.join(',')]
  let count = 0
  for (const header of headers) {
    count = Math.max(count, SAMPLE_VALUES[header]?.length || 0)
  }
  const rows = Math.max(2, count)
  for (let row = 0; row < rows; row += 1) {
    lines.push(
      headers
        .map((header) => SAMPLE_VALUES[header]?.[row] ?? `示例${row + 1}`)
        .join(','),
    )
  }
  matrixCsv.value = lines.join('\n')
}

function openMatrixDialog(): void {
  matrixVisible.value = true
  matrixError.value = ''
  matrixResult.value = null
  if (!matrixTemplateName.value || !templates.value.some((item) => item.name === matrixTemplateName.value)) {
    matrixTemplateName.value = currentTemplate.value || templates.value[0]?.name || ''
  }
  if (!matrixCsv.value.trim()) fillMatrixCsv()
}

function onMatrixTemplateChange(): void {
  fillMatrixCsv()
  matrixResult.value = null
}

async function runMatrix(): Promise<void> {
  if (matrixRendering.value) return
  if (!matrixTemplateName.value) {
    matrixError.value = '请先选择分镜模板'
    return
  }
  if (matrixParsed.value.error) {
    matrixError.value = matrixParsed.value.error
    return
  }
  if (!matrixParsed.value.rows.length) {
    matrixError.value = '变量表至少需要 1 行数据'
    return
  }
  if (matrixTotal.value > 20) {
    matrixError.value = `单次最多 20 条，当前 ${matrixTotal.value} 条，请减少行数或画幅`
    return
  }
  matrixRendering.value = true
  matrixError.value = ''
  matrixResult.value = null
  try {
    matrixResult.value = await renderVideoMatrix({
      template: matrixTemplateName.value,
      variables: matrixParsed.value.rows,
      aspects: matrixAspects.value,
      asset_dir: '',
    })
    if (matrixResult.value.ok) {
      ElMessage.success(`批量生成完成：${matrixResult.value.summary.ok}/${matrixResult.value.summary.total} 条通过校验`)
    } else {
      ElMessage.warning(`批量生成完成，${matrixResult.value.summary.failed} 条未通过校验`)
    }
  } catch (error) {
    matrixError.value = error instanceof Error ? error.message : '批量生成失败'
  } finally {
    matrixRendering.value = false
  }
}

async function loadWorkspace(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [st, tpl] = await Promise.all([getVideoRenderStatus(), listVideoTemplates()])
    status.value = st
    platforms.value = st.platforms || []
    aspects.value = st.aspects || []
    templates.value = tpl.items
    if (!platforms.value.some((item) => item.id === platformId.value)) {
      platformId.value = platforms.value[0]?.id || 'douyin'
    }
    const queryName = typeof route.query.template === 'string' ? route.query.template : ''
    if (queryName) await openTemplateByName(queryName, true)
    else if (templates.value.length && !currentTemplate.value) {
      await openTemplateByName(templates.value[0].name, true)
    }
    // 从「素材分析 → 效果总览」带着高效素材共性跳转过来：预填 AI 一键成片需求
    const queryBrief = typeof route.query.aiBrief === 'string' ? route.query.aiBrief.trim() : ''
    if (queryBrief) {
      activeTool.value = 'ai'
      aiMode.value = 'auto'
      aiAutoPrompt.value = queryBrief
      ElMessage.info('已带入生成需求（来自素材分析），确认后点击「生成」即可出片')
    }
    await Promise.all([refreshAssets(true), refreshBrands(true)])
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '视频工坊加载失败'
  } finally {
    loading.value = false
    loaded.value = true
  }
}

onMounted(() => {
  void loadWorkspace()
})

onBeforeUnmount(() => {
  stopPreview()
  stopAiProgress()
  if (copyTimer) window.clearTimeout(copyTimer)
})
</script>

<template>
  <div class="settings-view video-studio-view" v-loading="loading && !loaded">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>视频工坊</h1>
          <p v-if="loadError && !loaded">视频工坊加载失败</p>
          <p v-else-if="!loaded">正在加载视频工坊…</p>
          <p v-else>
            共 {{ templates.length }} 个分镜模板 · 当前 {{ currentTemplate || '新建分镜' }} · 总时长
            {{ formatTime(totalDuration) }}
          </p>
        </div>
        <div class="page-actions vs-actions">
          <el-button
            type="primary"
            class="vs-hero-btn"
            :icon="MagicStick"
            :disabled="toolBusy"
            :class="{ 'vs-nav-active': activeTool === 'ai' }"
            @click="openAiDialog('auto')"
          >
            AI 一键成片
          </el-button>
          <div class="vs-tool-group" role="group" aria-label="创作工具">
            <el-button
              size="small"
              :icon="VideoPlay"
              :disabled="toolBusy"
              :class="{ 'vs-nav-active': activeTool === 'autoedit' }"
              @click="openAutoEditDialog"
            >
              按脚本粗剪
            </el-button>
            <el-button
              size="small"
              :icon="FolderOpened"
              :disabled="toolBusy"
              :class="{ 'vs-nav-active': activeTool === 'assets' }"
              @click="openAssetDialog('image')"
            >
              素材库
              <span v-if="assetsLoaded" class="vs-btn-count">{{ assetCounts.all }}</span>
            </el-button>
            <el-button
              size="small"
              :icon="Tickets"
              :disabled="toolBusy"
              :class="{ 'vs-nav-active': activeTool === 'history' }"
              @click="openHistoryDialog('compare')"
            >
              审片与版本
            </el-button>
            <el-button
              size="small"
              :icon="EditPen"
              :disabled="toolBusy || !templates.length"
              :class="{ 'vs-nav-active': activeTool === 'matrix' }"
              @click="openMatrixDialog"
            >
              批量生成
            </el-button>
          </div>
          <span class="vs-actions-divider" aria-hidden="true"></span>
          <el-button size="small" :icon="Plus" :disabled="toolBusy" @click="startNewStoryboard">
            新建分镜
          </el-button>
          <el-button
            size="small"
            text
            :loading="refreshing"
            :disabled="toolBusy"
            title="刷新模板与状态"
            @click="refreshTemplates()"
          >
            <el-icon><Refresh /></el-icon>
          </el-button>
        </div>
      </header>

      <div v-if="loadError && !loaded" class="list-panel">
        <AsyncState variant="error" title="视频工坊加载失败" :description="loadError" @retry="loadWorkspace" />
      </div>

      <template v-else>
        <div v-if="status" class="vs-status-bar" :class="{ warn: !status.tts.available }">
          <span
            class="vs-status-chip"
            :class="status.ffmpeg.available ? 'ok' : 'bad'"
            :title="status.ffmpeg.available ? '渲染引擎正常' : 'ffmpeg 不可用，无法渲染成片'"
          >
            <i class="vs-status-dot" :class="{ ok: status.ffmpeg.available, bad: !status.ffmpeg.available }"></i>
            渲染引擎 {{ status.ffmpeg.available ? 'ffmpeg 可用' : '不可用' }}
          </span>
          <span
            class="vs-status-chip"
            :class="status.tts.available ? 'ok' : 'warn'"
            :title="status.tts.available ? `${status.tts.provider_label} · ${status.tts.voices.length} 个音色` : '未配置 TTS，口播不可用；可在设置中配置在线 TTS'"
          >
            <i class="vs-status-dot" :class="{ ok: status.tts.available, bad: !status.tts.available }"></i>
            配音 {{ status.tts.available ? `${status.tts.provider_label} · ${status.tts.voices.length} 音色` : '未配置 TTS' }}
          </span>
          <span
            class="vs-status-chip info"
            title="分镜校验通过后，可用「投放预检与质量检测」排查广告法极限词、文字安全区，并从脚本策略、开头钩子、剪辑节奏、画面素材、声音配音、文案可读性、转化引导、合规适配八个维度评分"
          >
            预检：极限词 / 安全区 / 8 维质量评分
          </span>
        </div>

        <template v-if="activeTool === 'studio'">
        <div v-if="revisionContext" class="vs-revision-banner">
          <div class="vs-revision-icon"><el-icon><Tickets /></el-icon></div>
          <div class="vs-revision-main">
            <div class="vs-revision-title">
              <strong>修订模式 · 来自审片「{{ revisionContext.shareTitle || revisionContext.jobId }}」</strong>
              <span class="vs-muted">{{ revisionContext.file }}</span>
            </div>
            <p v-if="!revisionContext.fromSidecar" class="vs-revision-warn">
              旧任务缺少原始素材路径，背景已用占位纯色还原，请检查后重新渲染。
            </p>
            <ul v-if="revisionContext.feedback.length" class="vs-revision-feedback">
              <li v-for="(fb, idx) in revisionContext.feedback" :key="idx">
                <span>{{ fb.reviewer }} · {{ fb.decision_label }}</span>
                <p>{{ fb.comment || '（无补充说明）' }}</p>
              </li>
            </ul>
            <p v-else class="vs-revision-empty">该审片链接暂无评审意见，可先作为修订草稿继续编辑。</p>
          </div>
          <el-button size="small" text @click="revisionContext = null">退出修订</el-button>
        </div>

        <div v-if="aiNotice.length" class="vs-ai-banner">
          <div class="vs-ai-banner-icon"><el-icon><MagicStick /></el-icon></div>
          <div class="vs-ai-banner-body">
            <strong>{{ aiNoticeTitle }}</strong>
            <ul>
              <li v-for="(tip, idx) in aiNotice" :key="idx">{{ tip }}</li>
            </ul>
          </div>
          <el-button size="small" text @click="aiNotice = []">知道了</el-button>
        </div>

        <div class="vs-layout">
          <!-- 左：模板库 -->
          <aside class="vs-panel vs-template-panel">
            <div class="vs-panel-head">
              <strong>分镜模板库</strong>
              <span class="vs-muted">{{ templates.length }} 个</span>
            </div>
            <el-input
              v-model="templateKeyword"
              size="small"
              clearable
              placeholder="搜索模板或占位符"
              class="vs-template-search"
            >
              <template #prefix><el-icon><Search /></el-icon></template>
            </el-input>
            <div v-if="templateLoading && !templates.length" class="vs-template-skeleton" aria-label="模板加载中">
              <div v-for="row in 4" :key="row" class="vs-skeleton-card">
                <i class="vs-skeleton-line w-60"></i>
                <i class="vs-skeleton-line w-90"></i>
                <i class="vs-skeleton-line w-40"></i>
              </div>
            </div>
            <div v-else-if="!filteredTemplates.length" class="vs-template-empty">
              {{ templates.length ? '没有匹配的模板' : '暂无模板，可在中间编辑后保存为分镜' }}
            </div>
            <ul v-else class="vs-template-list">
              <li
                v-for="tpl in filteredTemplates"
                :key="tpl.file + tpl.name"
                class="vs-template-item"
                :class="{ active: currentTemplate === tpl.name }"
                @click="openTemplateByName(tpl.name)"
              >
                <div class="vs-template-name">{{ tpl.name }}</div>
                <div class="vs-template-meta">
                  {{ tpl.scene_count }} 镜 · {{ formatTime(tpl.duration) }} · {{ tpl.width }}×{{ tpl.height }}
                </div>
                <div v-if="tpl.placeholders.length" class="vs-template-tags">
                  <el-tag v-for="ph in tpl.placeholders.slice(0, 4)" :key="ph" size="small" type="info">
                    {{ wrapPlaceholder(ph) }}
                  </el-tag>
                </div>
                <div v-if="tpl.has_voiceover || tpl.has_bgm" class="vs-template-flags">
                  <span v-if="tpl.has_voiceover">口播</span>
                  <span v-if="tpl.has_bgm">BGM</span>
                </div>
              </li>
            </ul>
          </aside>

          <!-- 中：可视化编辑 -->
          <main class="vs-panel vs-editor-panel">
            <div class="vs-panel-head">
              <div class="vs-editor-titlerow">
                <strong>{{ currentTemplate ? `编辑：${currentTemplate}` : '新建分镜' }}</strong>
                <span v-if="savedName" class="vs-saved-hint">已保存为 {{ savedName }}</span>
              </div>
              <div class="vs-editor-actions">
                <el-button size="small" :loading="saving" @click="saveStoryboard">保存为分镜</el-button>
              </div>
            </div>

            <div class="vs-meta-grid">
              <label class="vs-field vs-field-name">
                <span>分镜名称</span>
                <el-input v-model="editor.name" placeholder="如：夏日新品_投流A" />
              </label>
              <label class="vs-field">
                <span>宽 × 高（像素）</span>
                <div class="vs-size-row">
                  <el-input-number v-model="editor.width" :min="180" :max="2160" :step="2" controls-position="right" />
                  <span class="vs-multiply">×</span>
                  <el-input-number v-model="editor.height" :min="180" :max="2160" :step="2" controls-position="right" />
                </div>
              </label>
              <label class="vs-field vs-field-fps">
                <span>帧率</span>
                <el-input-number v-model="editor.fps" :min="15" :max="60" controls-position="right" />
              </label>
              <div class="vs-field vs-field-aspects">
                <span>快捷画幅</span>
                <div class="vs-aspect-buttons">
                  <button
                    v-for="item in aspects"
                    :key="item.value"
                    type="button"
                    class="vs-chip-btn"
                    :class="{ active: editor.width === item.width && editor.height === item.height }"
                    @click="applyAspectSize(item)"
                  >
                    {{ item.value }}
                  </button>
                </div>
              </div>
            </div>

            <el-collapse class="vs-global-collapse">
              <el-collapse-item title="全局配音、BGM 与品牌包（可选）" name="global">
                <div class="vs-global-grid">
                  <label class="vs-field">
                    <span>全局配音音色</span>
                    <el-select
                      v-model="editor.ttsVoice"
                      filterable
                      allow-create
                      default-first-option
                      clearable
                      :placeholder="defaultVoiceLabel ? `留空使用默认：${defaultVoiceLabel}` : '留空使用默认音色'"
                    >
                      <el-option-group
                        v-for="group in ttsVoiceGroups"
                        :key="group.label"
                        :label="group.label"
                      >
                        <el-option
                          v-for="voice in group.options"
                          :key="voice.id || voice.name"
                          :label="voice.label || voice.name"
                          :value="voice.id || voice.name"
                        >
                          <div class="vs-voice-option">
                            <span>{{ voice.label || voice.name }}</span>
                            <small v-if="voice.desc">{{ voice.desc }}</small>
                          </div>
                        </el-option>
                      </el-option-group>
                    </el-select>
                    <small class="vs-field-hint">
                      共 {{ status?.tts.voices.length || 0 }} 个音色可选；支持基础音色 × 风格变体，也可直接输入自定义音色名
                    </small>
                  </label>
                  <label class="vs-field">
                    <span>语速（-10 ~ 10）</span>
                    <el-input-number v-model="editor.ttsRate" :min="-10" :max="10" controls-position="right" />
                  </label>
                  <label class="vs-field">
                    <span>BGM（素材库音频）</span>
                    <el-select
                      v-model="editor.bgmPath"
                      filterable
                      allow-create
                      default-first-option
                      clearable
                      placeholder="选择或输入音频素材名，留空不加 BGM"
                    >
                      <el-option
                        v-for="item in audioAssets"
                        :key="item.name"
                        :label="item.name"
                        :value="item.name"
                      />
                    </el-select>
                    <small class="vs-field-hint">
                      <button type="button" class="vs-link-btn" @click="openAssetDialog('audio')">打开素材库上传 BGM</button>
                      · 支持 mp3 / wav / m4a / aac
                    </small>
                  </label>
                  <label class="vs-field">
                    <span>BGM 音量（0 ~ 1）</span>
                    <el-input-number v-model="editor.bgmVolume" :min="0" :max="1" :step="0.05" controls-position="right" />
                  </label>
                </div>

                <div class="vs-brand-block">
                  <div class="vs-brand-head">
                    <div class="vs-brand-title">
                      <strong>品牌包</strong>
                      <span class="vs-field-hint">Logo、主色字幕、水印、底部免责声明与品牌片尾，统一套用到整条成片</span>
                    </div>
                    <el-switch v-model="editor.brand.useBrand" active-text="启用" />
                  </div>

                  <template v-if="editor.brand.useBrand">
                    <div class="vs-brand-preset-row">
                      <el-select
                        v-model="editor.brand.presetId"
                        filterable
                        clearable
                        placeholder="套用已保存的品牌预设"
                        @change="selectBrandPreset"
                      >
                        <el-option
                          v-for="preset in brandPresets"
                          :key="preset.id"
                          :label="preset.name"
                          :value="preset.id"
                        />
                      </el-select>
                      <el-button size="small" :loading="brandSaving" @click="saveCurrentBrand">
                        {{ editor.brand.presetId ? '更新预设' : '保存为预设' }}
                      </el-button>
                      <el-button
                        v-if="editor.brand.presetId"
                        size="small"
                        :icon="Delete"
                        :loading="brandDeleting"
                        title="删除品牌预设"
                        @click="deleteCurrentBrand"
                      />
                    </div>

                    <div class="vs-brand-grid">
                      <label class="vs-field">
                        <span>品牌主色（字幕条与片尾背景）</span>
                        <div class="vs-color-row">
                          <input v-model="editor.brand.brandColor" type="color" class="vs-color-picker" />
                          <el-input v-model="editor.brand.brandColor" placeholder="#2563EB" />
                        </div>
                      </label>
                      <label class="vs-field">
                        <span>品牌 Logo（素材库图片，可留空）</span>
                        <el-select
                          v-model="editor.brand.logo"
                          filterable
                          allow-create
                          default-first-option
                          clearable
                          placeholder="选择图片素材或留空"
                        >
                          <el-option
                            v-for="item in imageAssets"
                            :key="item.name"
                            :label="item.name"
                            :value="item.name"
                          />
                        </el-select>
                        <small class="vs-field-hint">
                          <button type="button" class="vs-link-btn" @click="openAssetDialog('image')">上传 Logo 图片</button>
                        </small>
                      </label>
                      <label class="vs-field">
                        <span>Logo 位置</span>
                        <el-select v-model="editor.brand.logoPosition">
                          <el-option label="左上角" value="top-left" />
                          <el-option label="右上角" value="top-right" />
                          <el-option label="左下角" value="bottom-left" />
                          <el-option label="右下角" value="bottom-right" />
                        </el-select>
                      </label>
                      <label class="vs-field">
                        <span>Logo 宽度占比（4 ~ 30%）</span>
                        <el-input-number
                          v-model="editor.brand.logoScale"
                          :min="4"
                          :max="30"
                          :step="1"
                          controls-position="right"
                        />
                      </label>
                      <label class="vs-field">
                        <span>Logo 不透明度（0.1 ~ 1）</span>
                        <el-input-number
                          v-model="editor.brand.logoOpacity"
                          :min="0.1"
                          :max="1"
                          :step="0.05"
                          controls-position="right"
                        />
                      </label>
                      <label class="vs-field">
                        <span>水印文字（可选，最多 40 字）</span>
                        <el-input
                          v-model="editor.brand.watermarkText"
                          maxlength="40"
                          clearable
                          placeholder="如：官方旗舰店 / 品牌名"
                        />
                      </label>
                      <label class="vs-field">
                        <span>水印不透明度（0.05 ~ 0.6）</span>
                        <el-input-number
                          v-model="editor.brand.watermarkOpacity"
                          :min="0.05"
                          :max="0.6"
                          :step="0.05"
                          controls-position="right"
                        />
                      </label>
                      <label class="vs-field vs-field-wide">
                        <span>底部免责声明（最多 120 字）</span>
                        <el-input
                          v-model="editor.brand.disclaimer"
                          maxlength="120"
                          show-word-limit
                          clearable
                          placeholder="如：效果因人而异，具体以实际使用为准"
                        />
                      </label>
                    </div>

                    <div class="vs-outro-block">
                      <div class="vs-outro-title">
                        <strong>品牌片尾</strong>
                        <span class="vs-field-hint">填写任意片尾文案即自动追加到成片最后，使用品牌主色背景；片尾口播会自动生成配音</span>
                      </div>
                      <div class="vs-brand-grid">
                        <label class="vs-field">
                          <span>片尾标题</span>
                          <el-input v-model="editor.brand.outroTitle" maxlength="120" clearable placeholder="如：关注我们，领专属优惠" />
                        </label>
                        <label class="vs-field">
                          <span>片尾字幕</span>
                          <el-input v-model="editor.brand.outroSubtitle" maxlength="160" clearable placeholder="如：点击左下角查看详情" />
                        </label>
                        <label class="vs-field">
                          <span>片尾时长（1 ~ 8 秒）</span>
                          <el-input-number
                            v-model="editor.brand.outroDuration"
                            :min="1"
                            :max="8"
                            :step="0.5"
                            :precision="1"
                            controls-position="right"
                          />
                        </label>
                        <label class="vs-field vs-field-wide">
                          <span>片尾口播（可选，最多 220 字）</span>
                          <el-input
                            v-model="editor.brand.outroVoiceover"
                            maxlength="220"
                            show-word-limit
                            clearable
                            placeholder="如：现在下单，点击左下角领券"
                          />
                        </label>
                      </div>
                    </div>
                  </template>
                </div>
              </el-collapse-item>
            </el-collapse>

            <section class="vs-script-card">
              <div class="vs-script-head">
                <div class="vs-script-title">
                  <strong>拍摄脚本</strong>
                  <span class="vs-muted">
                    策划信息 {{ scriptCompleteness.filled }}/{{ scriptCompleteness.total }} 项 ·
                    分镜执行 {{ scriptCompleteness.sceneFilled }}/{{ scriptCompleteness.sceneTotal }} 镜
                  </span>
                </div>
                <div class="vs-script-actions">
                  <el-button size="small" text :icon="DocumentCopy" @click="copyShootingScript">复制拍摄脚本</el-button>
                  <el-button size="small" type="primary" plain :icon="VideoPlay" @click="openAutoEditDialog">
                    按脚本粗剪
                  </el-button>
                </div>
              </div>
              <p class="vs-script-hint">
                先策划脚本（主题 / 目标 / 人群 / 卖点 / 钩子 / CTA），再到素材库上传公司自拍视频，用「按脚本粗剪」自动匹配镜头、选段并设置起点 / 倍速 / 原声，最后看成片质量报告。
              </p>
              <div class="vs-script-grid">
                <label class="vs-field">
                  <span>主题 / 商品</span>
                  <el-input v-model="editor.script.theme" maxlength="60" clearable placeholder="如：清透控油散粉" />
                </label>
                <label class="vs-field">
                  <span>投放目标</span>
                  <el-input v-model="editor.script.goal" maxlength="80" clearable placeholder="如：种草 + 引导点击左下角下单" />
                </label>
                <label class="vs-field">
                  <span>目标人群</span>
                  <el-input v-model="editor.script.audience" maxlength="80" clearable placeholder="如：夏天通勤女生" />
                </label>
                <label class="vs-field">
                  <span>开头钩子（前 3 秒）</span>
                  <el-input v-model="editor.script.hook" maxlength="100" clearable placeholder="如：下午 T 区反光怎么办？" />
                </label>
                <label class="vs-field">
                  <span>核心卖点（分号分隔）</span>
                  <el-input v-model="editor.script.sellingPoints" maxlength="240" clearable placeholder="如：哑光控油；粉质细腻不结块" />
                </label>
                <label class="vs-field">
                  <span>行动引导（CTA）</span>
                  <el-input v-model="editor.script.cta" maxlength="80" clearable placeholder="如：点击左下角查看详情" />
                </label>
                <label class="vs-field vs-field-wide">
                  <span>拍摄注意事项</span>
                  <el-input
                    v-model="editor.script.shootingNotes"
                    maxlength="300"
                    clearable
                    placeholder="如：竖屏拍摄主体居中，字幕避开底部和右侧互动区，优先真实使用画面"
                  />
                </label>
              </div>
            </section>

            <div class="vs-scenes-head">
              <div class="vs-scenes-head-main">
                <strong>分镜镜头（{{ editor.scenes.length }}）</strong>
                <span class="vs-muted">每镜包含景别 / 运镜 / 画面 / 动作 / 素材建议与剪辑参数，可直接指导自拍素材粗剪</span>
              </div>
              <el-button
                size="small"
                type="primary"
                plain
                :icon="MagicStick"
                :loading="optimizing && optimizeMode === 'optimize'"
                :disabled="optimizing"
                @click="openOptimizeDialog('optimize')"
              >
                AI 优化文案
              </el-button>
            </div>

            <TransitionGroup name="vs-scene" tag="div" class="vs-scene-list">
              <article
                v-for="(scene, index) in editor.scenes"
                :key="scene.id"
                class="vs-scene-card"
                :class="{ active: activeSceneIndex === index }"
                @click="activeSceneIndex = index"
                @focusin="activeSceneIndex = index"
                @dragover.prevent
                @drop="onDrop(index)"
              >
                <div class="vs-scene-head">
                  <span
                    class="vs-drag-handle"
                    draggable="true"
                    title="拖拽排序"
                    @dragstart="onDragStart(index, $event)"
                    @dragend="dragIndex = null"
                  >⋮⋮</span>
                  <span class="vs-scene-index">第 {{ index + 1 }} 镜</span>
                  <el-input-number
                    v-model="scene.duration"
                    size="small"
                    :min="0.4"
                    :max="30"
                    :step="0.5"
                    :precision="2"
                    controls-position="right"
                    class="vs-duration-input"
                    @click.stop
                  />
                  <span class="vs-muted">秒</span>
                  <el-select v-model="scene.bgType" size="small" class="vs-bg-select" @click.stop>
                    <el-option label="纯色背景" value="color" />
                    <el-option label="图片背景" value="image" />
                    <el-option label="视频背景" value="video" />
                  </el-select>
                  <el-select v-model="scene.transition" size="small" class="vs-transition-select" @click.stop>
                    <el-option label="无转场" value="none" />
                    <el-option label="淡入 fade" value="fade" />
                  </el-select>
                  <div class="vs-scene-tools">
                    <el-button size="small" text :icon="ArrowUp" :disabled="index === 0" @click.stop="moveScene(index, -1)" />
                    <el-button size="small" text :icon="ArrowDown" :disabled="index === editor.scenes.length - 1" @click.stop="moveScene(index, 1)" />
                    <el-button size="small" text :icon="DocumentCopy" title="复制镜头" @click.stop="duplicateScene(index)" />
                    <el-button size="small" text type="danger" :icon="Delete" title="删除镜头" @click.stop="removeScene(index)" />
                  </div>
                </div>

                <div class="vs-bg-row">
                  <template v-if="scene.bgType === 'color'">
                    <input v-model="scene.color" type="color" class="vs-color-picker" @click.stop />
                    <el-input v-model="scene.color" size="small" placeholder="#101828" @click.stop />
                  </template>
                  <el-select
                    v-else-if="scene.bgType === 'image'"
                    v-model="scene.image"
                    size="small"
                    filterable
                    allow-create
                    default-first-option
                    clearable
                    placeholder="选择图片素材，或输入 assets 下相对文件名"
                    class="vs-bg-asset-select"
                    @click.stop
                  >
                    <el-option
                      v-for="item in imageAssets"
                      :key="item.name"
                      :label="item.name"
                      :value="item.name"
                    />
                  </el-select>
                  <el-select
                    v-else
                    v-model="scene.video"
                    size="small"
                    filterable
                    allow-create
                    default-first-option
                    clearable
                    placeholder="选择视频素材，或输入 assets 下相对文件名"
                    class="vs-bg-asset-select"
                    @click.stop
                  >
                    <el-option
                      v-for="item in videoAssets"
                      :key="item.name"
                      :label="item.name"
                      :value="item.name"
                    />
                  </el-select>
                </div>

                <div v-if="scene.bgType === 'video'" class="vs-edit-row" @click.stop>
                  <span class="vs-edit-row-label">剪辑参数</span>
                  <label class="vs-edit-field">
                    <span>素材起点</span>
                    <el-input-number
                      v-model="scene.trimStart"
                      size="small"
                      :min="0"
                      :max="600"
                      :step="0.5"
                      :precision="2"
                      controls-position="right"
                    />
                    <em>秒</em>
                  </label>
                  <label class="vs-edit-field">
                    <span>倍速</span>
                    <el-input-number
                      v-model="scene.speed"
                      size="small"
                      :min="0.5"
                      :max="2"
                      :step="0.05"
                      :precision="2"
                      controls-position="right"
                    />
                    <em>×</em>
                  </label>
                  <label class="vs-edit-field">
                    <span>原声音量</span>
                    <el-input-number
                      v-model="scene.sourceVolume"
                      size="small"
                      :min="0"
                      :max="1"
                      :step="0.05"
                      :precision="2"
                      controls-position="right"
                    />
                    <em>0~1</em>
                  </label>
                </div>

                <div class="vs-scene-fields">
                  <el-input v-model="scene.title" placeholder="主标题（最多 3 行）" @click.stop />
                  <el-input v-model="scene.subtitle" placeholder="底部字幕（最多 2 行）" @click.stop />
                </div>
                <div class="vs-voice-row">
                  <el-input
                    v-model="scene.voiceover"
                    type="textarea"
                    :rows="1"
                    autosize
                    resize="none"
                    placeholder="口播文案（可选）：保存后渲染时自动合成配音，镜头时长不足会自动延长"
                    @click.stop
                  />
                  <el-select
                    v-model="scene.voice"
                    class="vs-voice-input"
                    filterable
                    allow-create
                    default-first-option
                    clearable
                    placeholder="本镜音色（留空沿用全局）"
                    @click.stop
                  >
                    <el-option-group
                      v-for="group in ttsVoiceGroups"
                      :key="group.label"
                      :label="group.label"
                    >
                      <el-option
                        v-for="voice in group.options"
                        :key="voice.id || voice.name"
                        :label="voice.label || voice.name"
                        :value="voice.id || voice.name"
                      >
                        <div class="vs-voice-option">
                          <span>{{ voice.label || voice.name }}</span>
                          <small v-if="voice.desc">{{ voice.desc }}</small>
                        </div>
                      </el-option>
                    </el-option-group>
                  </el-select>
                </div>
                <div class="vs-scene-script" @click.stop>
                  <div class="vs-scene-script-title">拍摄脚本执行（指导拍摄与找素材）</div>
                  <div class="vs-scene-script-grid">
                    <el-input v-model="scene.shotType" size="small" clearable placeholder="景别：特写 / 近景 / 中景" />
                    <el-input v-model="scene.cameraMove" size="small" clearable placeholder="运镜：推近 / 固定 / 横移" />
                    <el-input v-model="scene.materialHint" size="small" clearable placeholder="素材建议：产品特写 / 上脸试用" />
                    <el-input v-model="scene.visual" size="small" clearable placeholder="画面内容：拍什么、怎么拍" />
                    <el-input v-model="scene.action" size="small" clearable placeholder="人物 / 手部动作" />
                  </div>
                </div>
              </article>
            </TransitionGroup>

            <button type="button" class="vs-add-scene" @click="addScene">
              <el-icon><Plus /></el-icon>添加镜头
            </button>
          </main>

          <!-- 右：预览 + 预检 + 渲染 -->
          <aside class="vs-side-col">
            <section class="vs-panel vs-preview-panel">
              <div class="vs-panel-head">
                <strong>手机预览</strong>
                <div class="vs-preview-controls">
                  <span class="vs-muted">第 {{ activeSceneIndex + 1 }}/{{ editor.scenes.length }} 镜</span>
                  <el-button size="small" text :icon="VideoPlay" :disabled="editor.scenes.length <= 1" @click="togglePreview">
                    {{ previewPlaying ? '暂停' : '轮播' }}
                  </el-button>
                </div>
              </div>
              <div class="vs-phone-wrap">
                <div class="vs-phone" :style="phoneStyle">
                  <div class="vs-phone-topbar">
                    <span v-if="currentScene?.voiceover" class="vs-phone-badge">🔊 口播</span>
                    <span class="vs-phone-time"><RollingNumber :text="sceneTime(currentScene?.duration)" :duration="450" /></span>
                  </div>
                  <div
                    v-if="editor.brand.useBrand && editor.brand.logo"
                    class="vs-phone-logo"
                    :class="`pos-${editor.brand.logoPosition}`"
                  >
                    LOGO
                  </div>
                  <div
                    v-if="editor.brand.useBrand && editor.brand.watermarkText"
                    class="vs-phone-watermark"
                  >
                    {{ editor.brand.watermarkText }}
                  </div>
                  <div :key="`t-${activeSceneIndex}`" class="vs-phone-title vs-phone-swap">
                    {{ currentScene?.title || '主标题预览' }}
                  </div>
                  <div
                    v-if="currentScene?.subtitle"
                    :key="`s-${activeSceneIndex}`"
                    class="vs-phone-subtitle vs-phone-swap-delayed"
                    :style="phoneSubtitleStyle"
                  >
                    {{ currentScene.subtitle }}
                  </div>
                  <div
                    v-if="editor.brand.useBrand && editor.brand.disclaimer"
                    class="vs-phone-disclaimer"
                  >
                    {{ editor.brand.disclaimer }}
                  </div>
                  <div v-if="hasOutro" class="vs-phone-outro-badge">
                    含片尾 +{{ Number(editor.brand.outroDuration || 0).toFixed(1) }}s
                  </div>
                  <div class="vs-phone-bg-label">{{ previewBackgroundLabel }}</div>
                </div>
              </div>
              <div v-if="editor.scenes.length > 1" class="vs-preview-dots">
                <button
                  v-for="(scene, index) in editor.scenes"
                  :key="scene.id"
                  type="button"
                  class="vs-dot"
                  :class="{ active: activeSceneIndex === index }"
                  :title="`第 ${index + 1} 镜`"
                  @click="activeSceneIndex = index"
                ></button>
              </div>
            </section>

            <section class="vs-panel vs-preflight-panel">
              <div class="vs-panel-head">
                <strong>投放预检与质量检测</strong>
                <el-select v-model="platformId" size="small" class="vs-platform-select">
                  <el-option v-for="item in platforms" :key="item.id" :label="item.label" :value="item.id" />
                </el-select>
              </div>
              <p v-if="activePlatform" class="vs-platform-notes">{{ activePlatform.notes }}</p>
              <div class="vs-preflight-actions">
                <el-button
                  type="primary"
                  plain
                  :icon="Monitor"
                  :loading="preflightLoading"
                  @click="runPreflight"
                >
                  运行预检与质量评分
                </el-button>
                <el-button size="small" text :icon="DataAnalysis" @click="openQualityDialog">质量报告</el-button>
                <span v-if="preflightDirty" class="vs-dirty-hint">内容已修改，建议重新检测</span>
              </div>
              <div v-if="preflightError" class="vs-error-box">{{ preflightError }}</div>
              <div v-if="preflight" class="vs-preflight-result">
                <div class="vs-preflight-head">
                  <div class="vs-score-badge" :class="preflight.publishable ? (preflight.warnings.length ? 'warn' : 'good') : 'bad'">
                    <strong><RollingNumber :text="String(preflight.score)" :duration="800" /></strong>
                    <span>{{ preflight.publishable ? (preflight.warnings.length ? '待优化' : '可投放') : '有阻断项' }}</span>
                  </div>
                  <div class="vs-preflight-verdict">
                    <strong>{{ preflight.verdict }}</strong>
                    <span>{{ preflight.platform.label }} · 合规/平台分 {{ preflight.score }}</span>
                  </div>
                </div>
                <div v-if="currentQuality" class="vs-quality-brief" :class="qualityGradeClass(currentQuality.grade)">
                  <div class="vs-quality-brief-head">
                    <div class="vs-quality-score">
                      <strong><RollingNumber :text="String(currentQuality.score)" :duration="800" /></strong>
                      <span>{{ currentQuality.grade }} 级 · {{ currentQuality.grade_label }}</span>
                    </div>
                    <div class="vs-quality-summary">
                      <strong>视频好不好：{{ currentQuality.summary }}</strong>
                      <div class="vs-quality-mini-bars">
                        <span v-for="dim in currentQuality.dimensions" :key="dim.key" :title="`${dim.label}：${dim.detail}`">
                          <em>{{ dim.label }}</em>
                          <i><b :style="{ width: `${dim.score}%` }"></b></i>
                          <small>{{ dim.score }}</small>
                        </span>
                      </div>
                      <el-button size="small" text :icon="DataAnalysis" @click="openQualityDialog">
                        查看完整质量报告与改进建议
                      </el-button>
                    </div>
                  </div>
                </div>
                <ul class="vs-check-list">
                  <li v-for="check in preflight.checks" :key="check.key" :class="check.ok ? 'ok' : check.level">
                    <el-icon v-if="check.ok"><CircleCheck /></el-icon>
                    <el-icon v-else><Warning /></el-icon>
                    <div>
                      <strong>{{ check.name }}</strong>
                      <p>{{ check.detail }}</p>
                    </div>
                  </li>
                </ul>
                <div v-if="preflight.compliance.hits.length" class="vs-compliance-hits">
                  <strong>广告法高风险用语（{{ preflight.compliance.hits.length }}）</strong>
                  <ul>
                    <li v-for="(hit, index) in preflight.compliance.hits.slice(0, 8)" :key="index">
                      <span class="vs-hit-where">{{ hit.scene ? `第 ${hit.scene} 镜 · ${hit.field_label}` : hit.field_label }}</span>
                      <span class="vs-hit-word">「{{ hit.word }}」</span>
                      <span class="vs-hit-tip">{{ hit.category }} · {{ hit.advice }}</span>
                    </li>
                  </ul>
                </div>
                <div class="vs-preflight-ai-row">
                  <div class="vs-preflight-ai-text">
                    <strong>AI 自动修复</strong>
                    <span>保留镜头数、时长、背景素材与品牌 / 配音 / BGM，只改文案与合规问题并自动重新预检</span>
                  </div>
                  <el-button
                    size="small"
                    type="primary"
                    plain
                    :icon="MagicStick"
                    :loading="optimizing && optimizeMode === 'fix'"
                    :disabled="optimizing"
                    @click="runAiFix"
                  >
                    AI 一键修复
                  </el-button>
                </div>
              </div>
            </section>

            <section class="vs-panel vs-render-panel">
              <div class="vs-panel-head">
                <strong>渲染成片</strong>
                <span class="vs-muted">成片自动校验 H.264 / AAC / 音量</span>
              </div>
              <div class="vs-render-block">
                <div class="vs-render-label">多尺寸套件（可多选；不选按当前画布）</div>
                <el-checkbox-group v-model="variants" class="vs-variant-group">
                  <el-checkbox-button v-for="item in aspects" :key="item.value" :value="item.value">
                    {{ item.value }}
                  </el-checkbox-button>
                </el-checkbox-group>
              </div>
              <el-button
                type="primary"
                size="large"
                class="vs-render-btn"
                :icon="VideoCamera"
                :loading="rendering"
                @click="renderNow"
              >
                {{ rendering ? '正在渲染…' : variants.length ? `渲染 ${variants.length} 个尺寸` : '渲染成片' }}
              </el-button>
              <div v-if="renderError" class="vs-error-box">{{ renderError }}</div>
              <div v-if="renderResult" class="vs-render-result">
                <div class="vs-render-result-head">
                  <strong>{{ renderResult.ok ? '全部通过校验' : `${renderResult.summary.failed} 条未通过` }}</strong>
                  <div class="vs-result-head-actions">
                    <span>任务 {{ renderResult.job_id }} · {{ renderResult.summary.elapsed_sec ?? 0 }}s</span>
                    <el-button
                      size="small"
                      text
                      type="primary"
                      :icon="DataAnalysis"
                      :loading="qualityLoading"
                      @click="openRenderedQuality"
                    >
                      检测成片好不好
                    </el-button>
                    <el-button
                      size="small"
                      text
                      :icon="Download"
                      :loading="packagingJobId === renderResult.job_id"
                      @click="downloadPackage(renderResult.job_id)"
                    >
                      打包下载
                    </el-button>
                    <el-button
                      size="small"
                      text
                      :icon="Tickets"
                      @click="openHistoryDialog('review', renderResult.job_id)"
                    >
                      审片 / 对比
                    </el-button>
                  </div>
                </div>
                <div v-for="item in renderResult.items" :key="item.file || item.name" class="vs-render-item">
                  <div class="vs-render-item-main">
                    <el-tag v-if="item.aspect" size="small">{{ item.aspect }}</el-tag>
                    <strong>{{ item.name }}</strong>
                    <span class="vs-render-status" :class="item.ok ? 'ok' : 'bad'">
                      {{ item.ok ? '校验通过' : '未通过' }}
                    </span>
                  </div>
                  <p v-if="item.render" class="vs-render-meta">
                    {{ item.render.width }}×{{ item.render.height }} · {{ item.render.target_duration }}s ·
                    {{ (item.render.size_bytes / 1024 / 1024).toFixed(2) }}MB
                    <template v-if="item.render.voiceover_count"> · 口播 {{ item.render.voiceover_count }} 镜</template>
                  </p>
                  <p v-if="item.error" class="vs-render-error-text">{{ item.error }}</p>
                  <el-button
                    v-if="item.download_url"
                    size="small"
                    :icon="Download"
                    @click="downloadVideo(item.download_url, item.file)"
                  >
                    下载成片
                  </el-button>
                </div>
              </div>
            </section>
          </aside>
        </div>
        </template>
      </template>
    </div>

    <div v-if="loaded && activeTool !== 'studio'" class="settings-inner wide vs-tool-inner">
      <div class="vs-tool-header">
        <el-button :icon="ArrowLeft" :disabled="toolBusy" @click="backToStudio">返回编辑</el-button>
        <div class="vs-tool-header-text">
          <strong>{{ activeToolMeta.title }}</strong>
          <span>{{ activeToolMeta.subtitle }}</span>
        </div>
      </div>

    <!-- 模板批量生成 -->
    <section v-if="activeTool === 'matrix'" class="vs-tool-panel">
      <div class="vs-matrix-body">
        <div class="vs-matrix-row">
          <label class="vs-field vs-matrix-template">
            <span>分镜模板</span>
            <el-select v-model="matrixTemplateName" filterable @change="onMatrixTemplateChange">
              <el-option v-for="tpl in templates" :key="tpl.file + tpl.name" :label="tpl.name" :value="tpl.name" />
            </el-select>
          </label>
          <div class="vs-field">
            <span>占位符</span>
            <div class="vs-placeholder-chips">
              <el-tag v-if="!matrixPlaceholders.length" size="small" type="info">无（每行生成一条同款）</el-tag>
              <el-tag v-for="ph in matrixPlaceholders" :key="ph" size="small">{{ wrapPlaceholder(ph) }}</el-tag>
            </div>
          </div>
        </div>
        <div class="vs-field">
          <div class="vs-matrix-csv-head">
            <span>变量表（第一行是表头，字段名对应 {{ wrapPlaceholder('占位符') }}；支持逗号或 Tab 分隔，可直接从 Excel 粘贴）</span>
            <el-button size="small" text @click="fillMatrixCsv">填充示例</el-button>
          </div>
          <el-input
            v-model="matrixCsv"
            type="textarea"
            :rows="7"
            spellcheck="false"
            placeholder="卖点,价格&#10;清爽控油 12 小时,59&#10;温和保湿不拔干,69"
          />
          <div class="vs-matrix-summary">
            <span v-if="matrixParsed.error" class="vs-render-error-text">{{ matrixParsed.error }}</span>
            <span v-else>解析：{{ matrixParsed.rows.length }} 行数据 · 字段 {{ matrixParsed.headers.join('、') || '—' }}</span>
            <span :class="{ bad: matrixTotal > 20 }">计划生成 {{ matrixTotal }} 条（单次上限 20 条）</span>
          </div>
        </div>
        <div class="vs-field">
          <span>同时套用多尺寸（可选）</span>
          <el-checkbox-group v-model="matrixAspects" class="vs-variant-group">
            <el-checkbox-button v-for="item in aspects" :key="item.value" :value="item.value">
              {{ item.value }}
            </el-checkbox-button>
          </el-checkbox-group>
        </div>
        <div v-if="matrixError" class="vs-error-box">{{ matrixError }}</div>
        <div v-if="matrixResult" class="vs-render-result">
          <div class="vs-render-result-head">
            <strong>批量结果：成功 {{ matrixResult.summary.ok }} / {{ matrixResult.summary.total }}</strong>
            <div class="vs-result-head-actions">
              <span>任务 {{ matrixResult.job_id }} · {{ matrixResult.summary.elapsed_sec ?? 0 }}s</span>
              <el-button
                size="small"
                text
                :icon="Download"
                :loading="packagingJobId === matrixResult.job_id"
                @click="downloadPackage(matrixResult.job_id)"
              >
                打包下载
              </el-button>
              <el-button
                size="small"
                text
                :icon="Tickets"
                @click="matrixVisible = false; openHistoryDialog('review', matrixResult.job_id)"
              >
                审片 / 对比
              </el-button>
            </div>
          </div>
          <div v-for="item in matrixResult.items" :key="item.file || item.name" class="vs-render-item">
            <div class="vs-render-item-main">
              <el-tag v-if="item.aspect" size="small">{{ item.aspect }}</el-tag>
              <strong>{{ item.name }}</strong>
              <span class="vs-render-status" :class="item.ok ? 'ok' : 'bad'">{{ item.ok ? '校验通过' : '未通过' }}</span>
            </div>
            <p v-if="item.error" class="vs-render-error-text">{{ item.error }}</p>
            <el-button v-if="item.download_url" size="small" :icon="Download" @click="downloadVideo(item.download_url, item.file)">
              下载成片
            </el-button>
          </div>
        </div>
      </div>
      <div class="vs-tool-footer">
        <el-button :disabled="matrixRendering" @click="matrixVisible = false">返回编辑</el-button>
        <el-button
          type="primary"
          :icon="MagicStick"
          :loading="matrixRendering"
          :disabled="matrixRendering || Boolean(matrixParsed.error) || matrixTotal === 0 || matrixTotal > 20"
          @click="runMatrix"
        >
          {{ matrixRendering ? `正在批量渲染 ${matrixTotal} 条…` : `开始批量生成（${matrixTotal} 条）` }}
        </el-button>
      </div>
    </section>

    <!-- 审片与版本：版本对比 / 审片分享 / 投放数据 -->
    <section v-if="activeTool === 'history'" class="vs-tool-panel">
      <div class="vs-history-body">
        <div class="vh-tabs" role="tablist">
          <button
            type="button"
            class="vh-tab"
            :class="{ active: historyTab === 'compare' }"
            role="tab"
            @click="historyTab = 'compare'"
          >
            <el-icon><Monitor /></el-icon>
            版本对比
          </button>
          <button
            type="button"
            class="vh-tab"
            :class="{ active: historyTab === 'review' }"
            role="tab"
            @click="historyTab = 'review'"
          >
            <el-icon><Tickets /></el-icon>
            审片分享
            <span v-if="reviewShares.length" class="vh-tab-badge">{{ reviewShares.length }}</span>
          </button>
          <button
            type="button"
            class="vh-tab"
            :class="{ active: historyTab === 'performance' }"
            role="tab"
            @click="historyTab = 'performance'"
          >
            <el-icon><Promotion /></el-icon>
            投放数据
          </button>
          <button
            type="button"
            class="vh-tab"
            :class="{ active: historyTab === 'insights' }"
            role="tab"
            @click="historyTab = 'insights'"
          >
            <el-icon><DataAnalysis /></el-icon>
            投放复盘
            <span v-if="insights?.ranking.length" class="vh-tab-badge">{{ insights.ranking.length }}</span>
          </button>
        </div>

        <div v-if="jobsError" class="vh-error-row">
          <div class="vs-error-box">{{ jobsError }}</div>
          <el-button size="small" :icon="Refresh" @click="refreshHistory()">重试</el-button>
        </div>

        <div v-else-if="jobsLoading && !jobs.length" class="vh-loading">正在加载历史渲染任务…</div>

        <div v-else-if="!jobs.length" class="vh-empty">
          还没有历史渲染任务。先回到视频工坊渲染一条成片，再回来做版本对比、审片分享与投放数据回流。
        </div>

        <template v-else>
          <!-- 版本对比 -->
          <div v-if="historyTab === 'compare'" class="vh-tab-panel">
            <div class="vh-job-bar">
              <label class="vh-select-field">
                <span>基准版本（旧）</span>
                <el-select v-model="baseJobId" filterable placeholder="选择基准任务">
                  <el-option v-for="job in jobs" :key="job.job_id" :label="jobLabel(job)" :value="job.job_id" />
                </el-select>
              </label>
              <label class="vh-select-field">
                <span>对比版本（新）</span>
                <el-select v-model="targetJobId" filterable placeholder="选择对比任务" @change="onTargetJobChange">
                  <el-option v-for="job in jobs" :key="job.job_id" :label="jobLabel(job)" :value="job.job_id" />
                </el-select>
              </label>
              <div class="vh-job-bar-actions">
                <el-button type="primary" :icon="View" :loading="compareLoading" @click="runCompare()">
                  开始对比
                </el-button>
                <el-button :icon="Refresh" :loading="jobsLoading" @click="refreshHistory()">刷新</el-button>
              </div>
            </div>
            <p class="vh-tip">
              对比两个渲染任务的成片参数、分镜文本/镜头增删与口播变化；同一成片录入投放数据后，会同时展示 ROI / CTR / CVR / CPA 的版本差异。
            </p>
            <div v-if="compareError" class="vs-error-box">{{ compareError }}</div>
            <div v-else-if="compareLoading && !compareResult" class="vh-loading">正在对比两个版本…</div>
            <template v-else-if="compareResult">
              <div class="vh-compare-summary" :class="{ same: compareResult.same }">
                <el-icon>
                  <CircleCheck v-if="compareResult.same" />
                  <Warning v-else />
                </el-icon>
                <div>
                  <strong>{{ compareResult.same ? '两个版本内容一致' : `共 ${compareResult.summary.change_count} 处差异` }}</strong>
                  <span>
                    基准 {{ fmtDateTime(compareResult.base.created_at) }} → 对比 {{ fmtDateTime(compareResult.target.created_at) }}
                    <template v-if="!compareResult.same"> · 镜头变化 {{ compareResult.summary.scene_change_count }} 处</template>
                  </span>
                </div>
              </div>

              <div v-if="!compareResult.items.length" class="vh-empty small">两个任务里都没有可对比的成片条目。</div>
              <div v-for="item in compareResult.items" :key="item.key + item.index" class="vh-compare-item">
                <div class="vh-compare-item-head">
                  <strong>{{ item.name || item.key }}</strong>
                  <span v-if="item.base_item && item.target_item">
                    {{ item.base_file }} → {{ item.target_file }}
                  </span>
                  <span v-else-if="item.target_item" class="vh-new-tag">对比版本新增</span>
                  <span v-else class="vh-removed-tag">对比版本已移除</span>
                </div>

                <div v-if="item.performance" class="vh-perf-compare">
                  <div class="vh-perf-side">
                    <span class="vh-perf-side-label">基准版本投放</span>
                    <template v-if="item.performance.base">
                      <strong>{{ perfLine(item.performance.base) }}</strong>
                      <small>{{ perfLineSub(item.performance.base) }}</small>
                    </template>
                    <span v-else class="vh-muted">未录入投放数据</span>
                  </div>
                  <div class="vh-perf-side">
                    <span class="vh-perf-side-label">对比版本投放</span>
                    <template v-if="item.performance.target">
                      <strong>{{ perfLine(item.performance.target) }}</strong>
                      <small>{{ perfLineSub(item.performance.target) }}</small>
                    </template>
                    <span v-else class="vh-muted">未录入投放数据</span>
                  </div>
                  <div v-if="perfDeltaText(item.performance.delta)" class="vh-perf-delta">
                    变化：{{ perfDeltaText(item.performance.delta) }}
                  </div>
                  <div v-else-if="!item.performance.base || !item.performance.target" class="vh-perf-delta muted">
                    两个版本都录入投放数据后，才能计算指标变化。
                  </div>
                </div>

                <p v-if="!item.changes.length" class="vh-no-diff">该成片无参数或分镜差异</p>
                <div v-else class="vh-diff-list">
                  <div v-for="(change, idx) in item.changes" :key="`${change.scope}-${change.field}-${idx}`" class="vh-diff-row">
                    <span class="vh-diff-where">{{ changeScope(change) }}</span>
                    <span class="vh-diff-label">{{ change.label }}</span>
                    <span class="vh-diff-before">{{ formatChangeValue(change, change.before) }}</span>
                    <span class="vh-diff-arrow">→</span>
                    <span class="vh-diff-after">{{ formatChangeValue(change, change.after) }}</span>
                  </div>
                </div>
              </div>
            </template>
            <div v-else class="vh-empty small">选择基准版本与对比版本后，点击「开始对比」。</div>
          </div>

          <!-- 审片分享 -->
          <div v-else-if="historyTab === 'review'" class="vh-tab-panel">
            <div class="vh-job-bar">
              <label class="vh-select-field vh-grow">
                <span>审片任务</span>
                <el-select v-model="selectedJobId" filterable placeholder="选择渲染任务" @change="onSelectedJobChange">
                  <el-option v-for="job in jobs" :key="job.job_id" :label="jobLabel(job)" :value="job.job_id" />
                </el-select>
              </label>
              <div class="vh-job-bar-actions">
                <el-button
                  :icon="Download"
                  :loading="packagingJobId === selectedJobId"
                  :disabled="!selectedJobId"
                  @click="downloadPackage(selectedJobId)"
                >
                  打包下载
                </el-button>
                <el-button :icon="Refresh" :loading="jobsLoading" @click="refreshHistory()">刷新</el-button>
              </div>
            </div>

            <div class="vh-share-form">
              <div class="vh-section-title">
                新建审片链接
                <span class="vh-muted">免登录只读审片页，评审人可看成片、分镜与校验项，并提交通过/需修改意见</span>
              </div>
              <div class="vh-form-grid">
                <label class="vh-field vh-span-2">
                  <span>审片标题（可选）</span>
                  <el-input v-model="reviewForm.title" maxlength="120" placeholder="默认使用首个成片名称" />
                </label>
                <label class="vh-field">
                  <span>有效期</span>
                  <el-select v-model="reviewForm.expires_days">
                    <el-option :value="1" label="1 天" />
                    <el-option :value="3" label="3 天" />
                    <el-option :value="7" label="7 天" />
                    <el-option :value="14" label="14 天" />
                    <el-option :value="30" label="30 天" />
                  </el-select>
                </label>
                <label class="vh-field">
                  <span>访问密码（可选，1~32 位）</span>
                  <el-input v-model="reviewForm.password" maxlength="32" placeholder="留空表示凭链接直接查看" />
                </label>
                <label class="vh-field vh-span-2">
                  <span>审片说明（可选）</span>
                  <el-input
                    v-model="reviewForm.note"
                    maxlength="500"
                    placeholder="如：重点看前 3 秒钩子和结尾卖点，今天 18 点前反馈"
                  />
                </label>
              </div>
              <div v-if="reviewFormError" class="vs-error-box">{{ reviewFormError }}</div>
              <div class="vh-form-actions">
                <el-button
                  type="primary"
                  :icon="Tickets"
                  :loading="reviewCreating"
                  :disabled="!selectedJobId"
                  @click="createReviewLink"
                >
                  生成审片链接
                </el-button>
              </div>
            </div>

            <div v-if="reviewJustCreated" class="vh-created-box">
              <div class="vh-created-title">
                <el-icon><CircleCheck /></el-icon>
                <strong>审片链接已生成</strong>
                <span class="vh-muted">
                  {{ reviewJustCreated.protected ? '已设访问密码，请把密码单独告诉评审人' : '未设密码，持有链接即可查看' }}
                </span>
              </div>
              <p class="vh-created-url">{{ reviewLink(reviewJustCreated) }}</p>
              <div class="vh-created-actions">
                <el-button
                  type="primary"
                  size="small"
                  :icon="DocumentCopy"
                  @click="copyText(reviewLink(reviewJustCreated), reviewJustCreated.token)"
                >
                  {{ copiedToken === reviewJustCreated.token ? '已复制' : '复制审片链接' }}
                </el-button>
                <el-button size="small" :icon="View" @click="openReviewLink(reviewJustCreated.token)">
                  打开审片页
                </el-button>
              </div>
            </div>

            <div class="vh-section-title vh-history-title">
              该任务的审片链接
              <span class="vh-muted">共 {{ reviewShares.length }} 条</span>
            </div>
            <div v-if="reviewsError" class="vs-error-box">{{ reviewsError }}</div>
            <div v-else-if="reviewsLoading" class="vh-loading">正在加载审片链接…</div>
            <div v-else-if="!reviewShares.length" class="vh-empty small">
              还没有审片链接，点击上方「生成审片链接」把当前成片发给评审人。
            </div>
            <div v-else class="vh-share-list">
              <div
                v-for="share in reviewShares"
                :key="share.token"
                class="vh-share-card"
                :class="{ inactive: share.expired }"
              >
                <div class="vh-share-card-head">
                  <div class="vh-share-card-title">
                    <strong>{{ share.title }}</strong>
                    <el-tag v-if="share.revoked" size="small" type="info">已撤销</el-tag>
                    <el-tag v-else-if="share.expired" size="small" type="info">已过期</el-tag>
                    <el-tag v-else size="small" type="success">有效</el-tag>
                    <el-tag v-if="share.protected" size="small" type="warning">有密码</el-tag>
                  </div>
                  <div class="vh-share-card-actions">
                    <el-button
                      size="small"
                      type="primary"
                      plain
                      :icon="MagicStick"
                      :loading="revisionLoadingToken === share.token"
                      @click="loadRevisionFromShare(share)"
                    >
                      {{ share.feedback && share.feedback.length ? '按意见修订' : '载入分镜修订' }}
                    </el-button>
                    <el-button
                      size="small"
                      :icon="DocumentCopy"
                      :disabled="share.expired"
                      @click="copyText(reviewLink(share), share.token)"
                    >
                      {{ copiedToken === share.token ? '已复制' : '复制链接' }}
                    </el-button>
                    <el-button
                      size="small"
                      :icon="View"
                      :disabled="share.expired"
                      @click="openReviewLink(share.token)"
                    >
                      打开
                    </el-button>
                    <el-button
                      v-if="!share.revoked"
                      size="small"
                      type="danger"
                      plain
                      :icon="Delete"
                      @click="revokeReviewLink(share)"
                    >
                      撤销
                    </el-button>
                  </div>
                </div>
                <p v-if="share.note" class="vh-share-note">{{ share.note }}</p>
                <div class="vh-share-meta">
                  <span>创建 {{ fmtDateTime(share.created_at) }}</span>
                  <span>到期 {{ fmtDateTime(share.expires_at) }}</span>
                  <span>查看 {{ share.views }} 次</span>
                  <span>意见 {{ share.feedback_count }} 条</span>
                </div>
                <p class="vh-share-url">{{ reviewLink(share) }}</p>
                <div v-if="share.feedback && share.feedback.length" class="vh-feedback-list">
                  <div v-for="fb in share.feedback" :key="fb.id" class="vh-feedback-item">
                    <div class="vh-feedback-head">
                      <strong>{{ fb.reviewer }}</strong>
                      <el-tag
                        size="small"
                        :type="fb.decision === 'approve' ? 'success' : fb.decision === 'reject' ? 'danger' : 'info'"
                      >
                        {{ fb.decision_label }}
                      </el-tag>
                      <span>{{ fmtDateTime(fb.created_at) }}</span>
                    </div>
                    <p v-if="fb.comment">{{ fb.comment }}</p>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 投放数据 -->
          <div v-else-if="historyTab === 'performance'" class="vh-tab-panel">
            <div class="vh-job-bar">
              <label class="vh-select-field vh-grow">
                <span>关联渲染任务</span>
                <el-select v-model="selectedJobId" filterable placeholder="选择渲染任务" @change="onSelectedJobChange">
                  <el-option v-for="job in jobs" :key="job.job_id" :label="jobLabel(job)" :value="job.job_id" />
                </el-select>
              </label>
              <div class="vh-job-bar-actions">
                <el-button
                  :icon="Download"
                  :loading="packagingJobId === selectedJobId"
                  :disabled="!selectedJobId"
                  @click="downloadPackage(selectedJobId)"
                >
                  打包下载
                </el-button>
                <el-button :icon="Refresh" :loading="jobsLoading" @click="refreshHistory()">刷新</el-button>
              </div>
            </div>

            <div class="vh-perf-form">
              <div class="vh-section-title">
                录入投放数据
                <span class="vh-muted">按「渲染任务 + 成片文件」保存，重复保存同一成片会覆盖更新</span>
              </div>
              <div class="vh-form-grid">
                <label class="vh-field">
                  <span>成片文件</span>
                  <el-select
                    v-model="perfFile"
                    :disabled="jobDetailLoading || !jobItems.length"
                    placeholder="选择成片"
                    @change="onPerfFileChange"
                  >
                    <el-option
                      v-for="item in jobItems"
                      :key="item.file"
                      :label="`${item.aspect ? `${item.aspect} · ` : ''}${item.name}`"
                      :value="item.file"
                    />
                  </el-select>
                </label>
                <label class="vh-field">
                  <span>
                    关联投放创意
                    <span class="vh-muted">（绑定后可从投放数据自动拉取）</span>
                  </span>
                  <el-select
                    :model-value="perfLink?.creative_id ?? null"
                    filterable
                    remote
                    clearable
                    :remote-method="onPerfCreativeSearch"
                    :loading="perfCreativeSearching"
                    :disabled="!selectedJobId || !perfFile || perfLinkLoading"
                    :placeholder="perfLinkLoading ? '加载绑定中…' : '搜索创意标题绑定'"
                    class="vh-creative-select"
                    @change="onPerfCreativeSelect"
                  >
                    <el-option
                      v-for="option in perfCreativeOptions"
                      :key="option.creative_id"
                      :label="`${option.title}（#${option.creative_id}${option.in_flight ? ' · 在投' : ''}）`"
                      :value="option.creative_id"
                    />
                  </el-select>
                </label>
                <label class="vh-field">
                  <span>投放平台</span>
                  <el-select v-model="perfForm.platform">
                    <el-option v-for="p in perfPlatforms" :key="p.value" :label="p.label" :value="p.value" />
                  </el-select>
                </label>
                <label class="vh-field">
                  <span>开始日期</span>
                  <el-date-picker
                    v-model="perfForm.date_start"
                    type="date"
                    value-format="YYYY-MM-DD"
                    placeholder="开始日期"
                    class="vh-date-picker"
                  />
                </label>
                <label class="vh-field">
                  <span>结束日期</span>
                  <el-date-picker
                    v-model="perfForm.date_end"
                    type="date"
                    value-format="YYYY-MM-DD"
                    placeholder="结束日期"
                    class="vh-date-picker"
                  />
                </label>
                <label class="vh-field">
                  <span>曝光次数</span>
                  <el-input-number
                    v-model="perfForm.impressions"
                    :min="0"
                    :step="1000"
                    :precision="0"
                    controls-position="right"
                    class="vh-number-input"
                  />
                </label>
                <label class="vh-field">
                  <span>点击次数</span>
                  <el-input-number
                    v-model="perfForm.clicks"
                    :min="0"
                    :step="50"
                    :precision="0"
                    controls-position="right"
                    class="vh-number-input"
                  />
                </label>
                <label class="vh-field">
                  <span>转化数</span>
                  <el-input-number
                    v-model="perfForm.conversions"
                    :min="0"
                    :step="1"
                    :precision="0"
                    controls-position="right"
                    class="vh-number-input"
                  />
                </label>
                <label class="vh-field">
                  <span>消耗（元）</span>
                  <el-input-number
                    v-model="perfForm.spend"
                    :min="0"
                    :step="100"
                    :precision="2"
                    controls-position="right"
                    class="vh-number-input"
                  />
                </label>
                <label class="vh-field">
                  <span>成交金额（元）</span>
                  <el-input-number
                    v-model="perfForm.revenue"
                    :min="0"
                    :step="100"
                    :precision="2"
                    controls-position="right"
                    class="vh-number-input"
                  />
                </label>
                <label class="vh-field vh-span-2">
                  <span>备注（可选）</span>
                  <el-input v-model="perfForm.note" maxlength="300" placeholder="如：千川计划-新品A-7 天累计" />
                </label>
              </div>
              <div v-if="!perfNumbersValid" class="vs-error-box">
                点击次数不能大于曝光次数，转化数不能大于点击次数，请检查数据。
              </div>
              <div class="vh-metric-preview">
                <div v-for="card in perfPreviewCards" :key="card.label" class="vh-metric-card">
                  <span>{{ card.label }}</span>
                  <strong>{{ card.value }}</strong>
                </div>
              </div>
              <div v-if="perfFormError" class="vs-error-box">{{ perfFormError }}</div>
              <div class="vh-form-actions">
                <el-button
                  :icon="DataAnalysis"
                  :loading="perfFetchLoading"
                  :disabled="!selectedJobId || !perfFile || !perfLink?.creative_id"
                  :title="perfLink?.creative_id ? '按绑定创意从 ad_stat 聚合窗口数据自动填表' : '请先关联投放创意'"
                  @click="fetchFromPerformance"
                >
                  从投放数据拉取
                </el-button>
                <el-button :icon="Document" @click="pasteVisible = true">粘贴报表导入</el-button>
                <el-button
                  type="primary"
                  :icon="Promotion"
                  :loading="perfSaving"
                  :disabled="!selectedJobId || !perfFile || !perfNumbersValid"
                  @click="savePerformance"
                >
                  保存投放数据
                </el-button>
              </div>

              <el-dialog
                v-model="pasteVisible"
                title="粘贴平台报表导入"
                width="560px"
                append-to-body
              >
                <p class="vh-muted" style="margin: 0 0 8px; font-size: 12px">
                  从投放平台后台（千川/巨量/腾讯/磁力）导出的 CSV 中，连同<b>表头行</b>一起复制一行或多行数据粘贴到下面；
                  系统按列名自动识别 消耗 / 展示 / 点击 / 转化 / 成交 与日期，多行会自动求和。
                </p>
                <el-input
                  v-model="pasteText"
                  type="textarea"
                  :rows="7"
                  spellcheck="false"
                  placeholder="投放日期,计划名称,消耗（元）,展示次数,点击量,转化数,成交金额（元）&#10;2026-12-01,计划A,300,10000,300,9,900"
                />
                <template #footer>
                  <el-button @click="pasteVisible = false">取消</el-button>
                  <el-button type="primary" :loading="pasteLoading" @click="applyPastedRow">
                    解析并填入表单
                  </el-button>
                </template>
              </el-dialog>
            </div>

            <div class="vh-section-title vh-history-title">
              已录入投放数据
              <span class="vh-muted">共 {{ performanceList?.items.length || 0 }} 条</span>
            </div>
            <div v-if="performanceSummaryCards.length" class="vh-summary-strip">
              <span v-for="card in performanceSummaryCards" :key="card.label">
                {{ card.label }} <strong>{{ card.value }}</strong>
              </span>
            </div>
            <div v-if="performanceError" class="vs-error-box">{{ performanceError }}</div>
            <div v-else-if="performanceLoading" class="vh-loading">正在加载投放数据…</div>
            <div v-else-if="!performanceList?.items.length" class="vh-empty small">
              暂无投放数据。填写上方表单保存后，会自动计算 CTR / CVR / CPC / CPA / ROI / CPM。
            </div>
            <div v-else class="vh-perf-list">
              <div v-for="rec in performanceList.items" :key="rec.id" class="vh-perf-card">
                <div class="vh-perf-card-head">
                  <div class="vh-perf-card-title">
                    <strong>{{ rec.name || rec.file }}</strong>
                    <el-tag size="small">{{ platformLabel(rec.platform) }}</el-tag>
                  </div>
                  <el-button
                    size="small"
                    text
                    type="danger"
                    :icon="Delete"
                    :loading="perfDeletingId === rec.id"
                    @click="removePerformance(rec)"
                  >
                    删除
                  </el-button>
                </div>
                <div class="vh-perf-card-meta">
                  <span>任务 {{ rec.job_id }}</span>
                  <span v-if="rec.date_start || rec.date_end">
                    {{ rec.date_start || '—' }} ~ {{ rec.date_end || '—' }}
                  </span>
                  <span>{{ rec.updated_by || '—' }} 更新于 {{ fmtDateTime(rec.updated_at) }}</span>
                </div>
                <p v-if="rec.note" class="vh-perf-note">{{ rec.note }}</p>
                <div class="vh-metric-preview compact">
                  <div class="vh-metric-card">
                    <span>曝光 / 点击</span>
                    <strong>{{ fmtInt(rec.metrics.impressions) }} / {{ fmtInt(rec.metrics.clicks) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>CTR</span>
                    <strong>{{ fmtPct(rec.metrics.ctr) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>CVR</span>
                    <strong>{{ fmtPct(rec.metrics.cvr) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>消耗</span>
                    <strong>{{ fmtMoney(rec.metrics.spend) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>CPC</span>
                    <strong>{{ fmtMoney(rec.metrics.cpc) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>CPA</span>
                    <strong>{{ rec.metrics.cpa === null ? '—' : fmtMoney(rec.metrics.cpa) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>ROI</span>
                    <strong>{{ Number(rec.metrics.roi || 0).toFixed(2) }}</strong>
                  </div>
                  <div class="vh-metric-card">
                    <span>成交</span>
                    <strong>{{ fmtMoney(rec.metrics.revenue) }}</strong>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 投放复盘 -->
          <div v-else class="vh-tab-panel">
            <div class="vh-job-bar">
              <div class="vh-insights-intro">
                <strong>投放复盘</strong>
                <span class="vh-muted">汇总所有已录入投放数据的成片，按 ROI 排名并给出画幅 / 平台与优化建议</span>
              </div>
              <div class="vh-job-bar-actions">
                <el-button
                  :icon="DocumentCopy"
                  :disabled="!insights || !insights.ranking.length"
                  @click="copyInsightsReport"
                >
                  复制复盘报告
                </el-button>
                <el-button :icon="Refresh" :loading="insightsLoading" @click="loadInsights(false)">刷新</el-button>
              </div>
            </div>

            <div v-if="insightsError" class="vh-error-row">
              <div class="vs-error-box">{{ insightsError }}</div>
              <el-button size="small" :icon="Refresh" @click="loadInsights(false)">重试</el-button>
            </div>
            <div v-else-if="insightsLoading && !insights" class="vh-loading">正在汇总投放数据…</div>
            <div v-else-if="!insights || !insights.ranking.length" class="vh-empty small">
              暂无投放数据。先到「投放数据」页签录入成片的曝光、点击、转化、消耗与成交金额，这里会自动生成排名与复盘建议。
            </div>
            <template v-else>
              <div class="vh-metric-preview vh-insights-summary">
                <div class="vh-metric-card">
                  <span>成片数</span>
                  <strong>{{ insights.summary.count }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>总曝光</span>
                  <strong>{{ fmtInt(insights.summary.impressions) }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>CTR</span>
                  <strong>{{ fmtPct(insights.summary.ctr) }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>CVR</span>
                  <strong>{{ fmtPct(insights.summary.cvr) }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>总消耗</span>
                  <strong>{{ fmtMoney(insights.summary.spend) }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>总成交</span>
                  <strong>{{ fmtMoney(insights.summary.revenue) }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>ROI</span>
                  <strong>{{ Number(insights.summary.roi || 0).toFixed(2) }}</strong>
                </div>
                <div class="vh-metric-card">
                  <span>CPA</span>
                  <strong>{{ insights.summary.cpa === null ? '—' : fmtMoney(insights.summary.cpa) }}</strong>
                </div>
              </div>

              <div v-if="bestInsight || worstInsight" class="vh-insights-highlights">
                <div v-if="bestInsight" class="vh-highlight-card best">
                  <div class="vh-highlight-head">
                    <span>最佳成片</span>
                    <el-tag size="small" type="success">
                      ROI {{ Number(bestInsight.metrics.roi || 0).toFixed(2) }}
                    </el-tag>
                  </div>
                  <strong>{{ bestInsight.name || bestInsight.file }}</strong>
                  <small>
                    {{ bestInsight.platform_label || platformLabel(bestInsight.platform) }} ·
                    {{ bestInsight.aspect || '未知画幅' }} · 消耗 {{ fmtMoney(bestInsight.metrics.spend) }} ·
                    成交 {{ fmtMoney(bestInsight.metrics.revenue) }}
                  </small>
                  <small>
                    CTR {{ fmtPct(bestInsight.metrics.ctr) }} · CVR {{ fmtPct(bestInsight.metrics.cvr) }} · CPA
                    {{ bestInsight.metrics.cpa === null ? '—' : fmtMoney(bestInsight.metrics.cpa) }}
                  </small>
                </div>
                <div v-if="worstInsight" class="vh-highlight-card worst">
                  <div class="vh-highlight-head">
                    <span>待优化成片</span>
                    <el-tag size="small" type="warning">
                      ROI {{ Number(worstInsight.metrics.roi || 0).toFixed(2) }}
                    </el-tag>
                  </div>
                  <strong>{{ worstInsight.name || worstInsight.file }}</strong>
                  <small>
                    {{ worstInsight.platform_label || platformLabel(worstInsight.platform) }} ·
                    {{ worstInsight.aspect || '未知画幅' }} · 消耗 {{ fmtMoney(worstInsight.metrics.spend) }} ·
                    成交 {{ fmtMoney(worstInsight.metrics.revenue) }}
                  </small>
                  <small>
                    CTR {{ fmtPct(worstInsight.metrics.ctr) }} · CVR {{ fmtPct(worstInsight.metrics.cvr) }} · CPA
                    {{ worstInsight.metrics.cpa === null ? '—' : fmtMoney(worstInsight.metrics.cpa) }}
                  </small>
                </div>
              </div>

              <div v-if="insights.suggestions.length" class="vh-suggestion-list">
                <div class="vh-section-title">
                  复盘建议
                  <span class="vh-muted">基于当前投放数据自动生成</span>
                </div>
                <div
                  v-for="(sug, idx) in insights.suggestions"
                  :key="idx"
                  class="vh-suggestion-item"
                  :class="sug.level"
                >
                  <el-tag size="small" :type="insightLevelType(sug.level)">{{ insightLevelLabel(sug.level) }}</el-tag>
                  <div>
                    <strong>{{ sug.title }}</strong>
                    <p>{{ sug.detail }}</p>
                  </div>
                </div>
              </div>

              <div class="vh-section-title vh-history-title">
                成片排名
                <span class="vh-muted">按 ROI 优先排序，其次 CTR 与成交金额；未录入消耗的成片排在后面</span>
              </div>
              <div class="vh-rank-list">
                <div v-for="rec in insights.ranking" :key="rec.id" class="vh-rank-item">
                  <div class="vh-rank-badge" :class="{ top: rec.rank <= 3 }">{{ rec.rank }}</div>
                  <div class="vh-rank-main">
                    <div class="vh-rank-title">
                      <strong>{{ rec.name || rec.file }}</strong>
                      <el-tag size="small">{{ rec.platform_label || platformLabel(rec.platform) }}</el-tag>
                      <el-tag size="small" type="info">{{ rec.aspect || '未知画幅' }}</el-tag>
                      <span v-if="rec.template && rec.template !== rec.name" class="vh-muted">
                        模板 {{ rec.template }}
                      </span>
                    </div>
                    <div class="vh-rank-metrics">
                      <span>ROI <strong>{{ Number(rec.metrics.roi || 0).toFixed(2) }}</strong></span>
                      <span>CTR <strong>{{ fmtPct(rec.metrics.ctr) }}</strong></span>
                      <span>CVR <strong>{{ fmtPct(rec.metrics.cvr) }}</strong></span>
                      <span>消耗 <strong>{{ fmtMoney(rec.metrics.spend) }}</strong></span>
                      <span>成交 <strong>{{ fmtMoney(rec.metrics.revenue) }}</strong></span>
                      <span>CPA <strong>{{ rec.metrics.cpa === null ? '—' : fmtMoney(rec.metrics.cpa) }}</strong></span>
                    </div>
                    <div class="vh-rank-meta">
                      <span>任务 {{ rec.job_id }}</span>
                      <span v-if="rec.date_start || rec.date_end">
                        {{ rec.date_start || '—' }} ~ {{ rec.date_end || '—' }}
                      </span>
                      <span v-if="rec.note">{{ rec.note }}</span>
                    </div>
                  </div>
                </div>
              </div>

              <div v-if="insights.platforms.length || insights.aspects.length" class="vh-group-grid">
                <div v-if="insights.platforms.length" class="vh-group-card">
                  <div class="vh-section-title">平台表现</div>
                  <div v-for="row in insights.platforms" :key="row.key" class="vh-group-row">
                    <div class="vh-group-head">
                      <strong>{{ row.label }}</strong>
                      <span class="vh-muted">{{ row.count }} 条</span>
                    </div>
                    <div class="vh-rank-metrics">
                      <span>ROI <strong>{{ Number(row.metrics.roi || 0).toFixed(2) }}</strong></span>
                      <span>CTR <strong>{{ fmtPct(row.metrics.ctr) }}</strong></span>
                      <span>消耗 <strong>{{ fmtMoney(row.metrics.spend) }}</strong></span>
                      <span>成交 <strong>{{ fmtMoney(row.metrics.revenue) }}</strong></span>
                    </div>
                  </div>
                </div>
                <div v-if="insights.aspects.length" class="vh-group-card">
                  <div class="vh-section-title">画幅表现</div>
                  <div v-for="row in insights.aspects" :key="row.key" class="vh-group-row">
                    <div class="vh-group-head">
                      <strong>{{ row.label }}</strong>
                      <span class="vh-muted">{{ row.count }} 条</span>
                    </div>
                    <div class="vh-rank-metrics">
                      <span>ROI <strong>{{ Number(row.metrics.roi || 0).toFixed(2) }}</strong></span>
                      <span>CTR <strong>{{ fmtPct(row.metrics.ctr) }}</strong></span>
                      <span>消耗 <strong>{{ fmtMoney(row.metrics.spend) }}</strong></span>
                      <span>成交 <strong>{{ fmtMoney(row.metrics.revenue) }}</strong></span>
                    </div>
                  </div>
                </div>
              </div>
              <p class="vh-tip">
                生成时间：{{ fmtDateTime(insights.generated_at) }} · 在「投放数据」页签保存或删除记录后，本页会自动刷新。
              </p>
            </template>
          </div>
        </template>
      </div>
      <div class="vs-tool-footer">
        <el-button @click="historyVisible = false">返回编辑</el-button>
      </div>
    </section>

    <!-- AI 一键成片 / AI 生成分镜 -->
    <section v-if="activeTool === 'ai'" class="vs-tool-panel">
      <div class="vs-ai-dialog">
        <div class="vs-ai-mode-tabs">
          <button
            type="button"
            class="vs-ai-mode-tab"
            :class="{ active: aiMode === 'auto' }"
            :disabled="aiGenerating"
            @click="aiMode = 'auto'"
          >
            <el-icon><MagicStick /></el-icon>
            <div>
              <strong>一键成片</strong>
              <span>一句话描述，AI 自动完成分镜、品牌、配音、配乐、预检与渲染</span>
            </div>
          </button>
          <button
            type="button"
            class="vs-ai-mode-tab"
            :class="{ active: aiMode === 'precise' }"
            :disabled="aiGenerating"
            @click="aiMode = 'precise'"
          >
            <el-icon><EditPen /></el-icon>
            <div>
              <strong>精细生成</strong>
              <span>手动填写商品简报，只生成分镜草稿并载入编辑器</span>
            </div>
          </button>
        </div>

        <template v-if="aiMode === 'auto'">
          <div class="vs-ai-intro">
            只写一句话需求，AI 会自动规划商品 / 卖点 / 平台 / 时长，生成并润色分镜，套用你保存的品牌包与片尾，自动匹配音色配音和素材库 BGM，执行合规修复与投放预检，最后直接渲染出片。所有结果仍会完整载入编辑器，可继续微调。
          </div>
          <label class="vs-field">
            <span>一句话需求 *</span>
            <el-input
              v-model="aiAutoPrompt"
              type="textarea"
              :rows="4"
              maxlength="600"
              show-word-limit
              :disabled="aiGenerating"
              placeholder="例：清透控油散粉，夏天通勤女生，哑光控油不假白，第二件半价，高能种草风格"
            />
          </label>
          <div class="vs-ai-samples">
            <span class="vs-muted">试试：</span>
            <button
              v-for="(sample, idx) in aiAutoSamples"
              :key="idx"
              type="button"
              class="vs-ai-sample"
              :disabled="aiGenerating"
              @click="aiAutoPrompt = sample"
            >
              {{ sample }}
            </button>
          </div>
          <div class="vs-ai-auto-grid">
            <label class="vs-field">
              <span>投放平台</span>
              <el-select v-model="aiAutoPlatform" :disabled="aiGenerating">
                <el-option
                  v-for="item in aiAutoPlatformOptions"
                  :key="item.id"
                  :label="item.label"
                  :value="item.id"
                />
              </el-select>
            </label>
            <label class="vs-field">
              <span>品牌包</span>
              <el-select v-model="aiAutoBrandId" :disabled="aiGenerating">
                <el-option
                  v-for="item in aiAutoBrandOptions"
                  :key="item.id"
                  :label="item.label"
                  :value="item.id"
                />
              </el-select>
            </label>
            <label class="vs-field">
              <span>配音音色</span>
              <el-select
                v-model="aiAutoVoice"
                :disabled="aiGenerating || !aiAutoVoiceOptions.length"
              >
                <el-option label="自动按风格匹配音色" value="auto" />
                <el-option
                  v-for="voice in aiAutoVoiceOptions"
                  :key="voice.id || voice.name"
                  :label="`${voice.group_label || voice.base_label || voice.name} · ${voice.label || voice.style || ''}`"
                  :value="voice.id || voice.name"
                />
              </el-select>
            </label>
          </div>
          <div class="vs-ai-switches">
            <label class="vs-ai-switch">
              <el-switch v-model="aiAutoPolish" :disabled="aiGenerating" />
              <span>
                <strong>AI 自动润色</strong>
                <small>多一次模型调用，强化前 3 秒钩子与口播节奏</small>
              </span>
            </label>
            <label class="vs-ai-switch">
              <el-switch v-model="aiAutoRender" :disabled="aiGenerating" />
              <span>
                <strong>自动渲染成片</strong>
                <small>完成后直接出 MP4 并做画面 / 音轨校验</small>
              </span>
            </label>
          </div>
          <div v-if="aiGenerating" class="vs-ai-progress">
            <div class="vs-ai-progress-head">
              <span class="vs-ai-progress-spinner"></span>
              <strong>{{ aiAutoProgressText }}</strong>
            </div>
            <ol class="vs-ai-progress-list">
              <li
                v-for="(stepText, idx) in aiAutoProgressSteps"
                :key="idx"
                :class="{ active: idx === aiAutoProgressIndex, done: idx < aiAutoProgressIndex }"
              >
                {{ stepText }}
              </li>
            </ol>
          </div>
          <div v-if="aiError" class="vs-error-box vs-ai-error">{{ aiError }}</div>
          <div class="vs-ai-tip">
            流程：理解需求 → 生成分镜 → 润色文案 → 套品牌包 / 片尾 → 匹配音色配音与 BGM → 合规修复与投放预检 → 渲染校验。规划 / 生成 / 润色 / 修复按实际 token 计入积分；润色或渲染失败时会保留已生成的分镜。
          </div>
        </template>

        <template v-else>
          <div class="vs-ai-intro">
            填写商品信息，AI 会按投放平台与目标时长生成「钩子 → 痛点 → 卖点 → 利益点 → 行动引导」的完整分镜，并自动载入编辑器，后续可继续改文案、换背景、套品牌包。
          </div>
          <div class="vs-ai-grid">
            <label class="vs-field vs-field-wide">
              <span>商品 / 项目名称 *</span>
              <el-input
                v-model="aiForm.product"
                maxlength="80"
                show-word-limit
                placeholder="如：清透控油散粉"
              />
            </label>
            <label class="vs-field">
              <span>品牌名（可选）</span>
              <el-input v-model="aiForm.brandName" maxlength="80" placeholder="如：清透研究所" />
            </label>
            <label class="vs-field">
              <span>目标人群（可选）</span>
              <el-input v-model="aiForm.audience" maxlength="80" placeholder="如：夏天爱出油的通勤女生" />
            </label>
            <label class="vs-field vs-field-wide">
              <span>核心卖点 *（每行 1 条，或分号分隔）</span>
              <el-input
                v-model="aiForm.sellingPoints"
                type="textarea"
                :rows="3"
                maxlength="400"
                show-word-limit
                placeholder="如：上脸即刻哑光&#10;控油持妆 12 小时&#10;不假白不卡粉"
              />
            </label>
            <label class="vs-field">
              <span>投放平台</span>
              <el-select v-model="aiForm.platform" @change="onAiPlatformChange">
                <el-option
                  v-for="item in platforms"
                  :key="item.id"
                  :label="item.label"
                  :value="item.id"
                />
              </el-select>
            </label>
            <label class="vs-field">
              <span>画幅</span>
              <el-select v-model="aiForm.aspect">
                <el-option
                  v-for="item in aspects"
                  :key="item.value"
                  :label="`${item.value}（${item.width}×${item.height}）`"
                  :value="item.value"
                />
              </el-select>
            </label>
            <label class="vs-field">
              <span>镜头数量（3 ~ 8 镜）</span>
              <el-input-number
                v-model="aiForm.sceneCount"
                :min="3"
                :max="8"
                controls-position="right"
                @change="normalizeAiDuration()"
              />
            </label>
            <label class="vs-field">
              <span>目标总时长（秒）</span>
              <el-input-number
                v-model="aiForm.duration"
                :min="aiDurationMin"
                :max="aiDurationMax"
                controls-position="right"
                @change="normalizeAiDuration()"
              />
              <small class="vs-field-hint">{{ aiForm.sceneCount }} 镜建议 {{ aiDurationMin }} ~ {{ aiDurationMax }} 秒</small>
            </label>
            <label class="vs-field">
              <span>内容风格</span>
              <el-select v-model="aiForm.tone">
                <el-option v-for="tone in aiToneOptions" :key="tone" :label="tone" :value="tone" />
              </el-select>
            </label>
            <label class="vs-field">
              <span>活动 / 价格利益点（可选）</span>
              <el-input v-model="aiForm.offer" maxlength="120" placeholder="如：第二件半价，前 100 名送小样" />
            </label>
            <label class="vs-field vs-field-wide">
              <span>行动引导（可选）</span>
              <el-input v-model="aiForm.cta" maxlength="60" placeholder="如：点击左下角查看详情" />
            </label>
            <label class="vs-field vs-field-wide">
              <span>补充要求（可选）</span>
              <el-input
                v-model="aiForm.extra"
                type="textarea"
                :rows="2"
                maxlength="200"
                show-word-limit
                placeholder="如：开头用反问句，突出通勤场景，不要夸张功效"
              />
            </label>
          </div>
          <div v-if="aiError" class="vs-error-box vs-ai-error">{{ aiError }}</div>
          <div class="vs-ai-tip">
            生成会调用当前模型并按实际 token 计入积分；文案默认规避广告法高风险词，渲染前仍建议运行「投放预检」。
          </div>
        </template>
      </div>
      <div class="vs-tool-footer">
        <el-button :disabled="aiGenerating" @click="aiDialogVisible = false">返回编辑</el-button>
        <el-button
          v-if="aiMode === 'auto'"
          type="primary"
          :icon="MagicStick"
          :loading="aiGenerating"
          @click="runAiAutoProduce"
        >
          {{ aiGenerating ? 'AI 正在自动成片…' : 'AI 一键成片' }}
        </el-button>
        <el-button
          v-else
          type="primary"
          :icon="MagicStick"
          :loading="aiGenerating"
          @click="runAiGenerate"
        >
          {{ aiGenerating ? '正在生成分镜…' : '生成并载入编辑器' }}
        </el-button>
      </div>
    </section>

    <!-- AI 优化分镜文案 -->
    <section v-if="activeTool === 'optimize'" class="vs-tool-panel">
      <div class="vs-optimize-dialog">
        <div class="vs-ai-intro">
          保留镜头数量、总时长、背景素材、品牌包、配音与 BGM，只让 AI 改写标题 / 字幕 / 口播，并在完成后自动重新预检。
        </div>
        <div v-if="preflight?.compliance.hits.length" class="vs-optimize-hits">
          当前广告法命中 {{ preflight.compliance.hits.length }} 处：
          <span v-for="(hit, idx) in preflight.compliance.hits.slice(0, 6)" :key="idx">「{{ hit.word }}」</span>
          <small>如需直接修复合规，可直接使用预检面板的「AI 一键修复」。</small>
        </div>
        <label class="vs-field">
          <span>优化要求（可选）</span>
          <el-input
            v-model="optimizeInstruction"
            type="textarea"
            :rows="3"
            maxlength="300"
            show-word-limit
            :disabled="optimizing"
            placeholder="如：开头更抓人，突出通勤场景；字幕更短更有节奏；结尾行动引导更明确"
          />
        </label>
        <div v-if="optimizeError" class="vs-error-box">{{ optimizeError }}</div>
      </div>
      <div class="vs-tool-footer">
        <el-button :disabled="optimizing" @click="optimizeDialogVisible = false">返回编辑</el-button>
        <el-button
          type="primary"
          :icon="MagicStick"
          :loading="optimizing"
          @click="runAiOptimize(optimizeInstruction)"
        >
          {{ optimizing ? 'AI 正在优化…' : 'AI 优化并重新预检' }}
        </el-button>
      </div>
    </section>

    <!-- 按脚本从自拍素材粗剪 -->
    <section v-if="activeTool === 'autoedit'" class="vs-tool-panel">
      <div class="vs-autoedit-dialog">
        <div class="vs-ai-intro">
          不调用大模型，直接按当前拍摄脚本「景别 / 运镜 / 画面 / 素材建议 / 镜头时长」，对你上传的公司自拍视频切镜头、选片段，自动写入素材起点、倍速与原声音量，再套品牌包 / 配音 / BGM 并做质量评估。
        </div>
        <div
          v-if="scriptCompleteness.filled === 0 && scriptCompleteness.sceneFilled === 0"
          class="vs-autoedit-warn"
        >
          当前还没有填写拍摄脚本。建议先补全脚本，或使用「AI 一键成片 / AI 生成分镜」生成带景别、画面和素材建议的脚本，再回来粗剪；也可以直接粗剪，系统会自动补齐脚本字段。
        </div>
        <div class="vs-autoedit-block">
          <div class="vs-autoedit-head">
            <div>
              <strong>选择自拍视频素材（已选 {{ autoEditMaterials.length }} / {{ videoAssets.length }}）</strong>
              <span class="vs-muted">支持多条素材自动拆分镜头窗口并按脚本匹配</span>
            </div>
            <div class="vs-autoedit-head-tools">
              <el-input
                v-model="autoEditMaterialKeyword"
                size="small"
                clearable
                placeholder="搜索文件名"
                class="vs-autoedit-search"
              />
              <el-button size="small" text :disabled="!autoEditCandidateAssets.length" @click="toggleAllAutoEditMaterials">
                {{ allAutoEditMaterialsSelected() ? '取消全选' : '全选' }}
              </el-button>
            </div>
          </div>
          <div v-if="!videoAssets.length" class="vs-autoedit-empty">
            <span>素材库还没有视频素材，请先上传公司自拍的 MP4 / MOV 素材。</span>
            <el-button
              size="small"
              type="primary"
              plain
              :icon="Upload"
              @click="autoEditDialogVisible = false; openAssetDialog('video')"
            >
              去上传视频素材
            </el-button>
          </div>
          <div v-else-if="!autoEditCandidateAssets.length" class="vs-autoedit-empty">
            <span>没有匹配「{{ autoEditMaterialKeyword }}」的视频素材</span>
          </div>
          <div v-else class="vs-autoedit-assets">
            <el-checkbox-group v-model="autoEditMaterials">
              <el-checkbox
                v-for="item in autoEditCandidateAssets"
                :key="item.name"
                :value="item.name"
                border
                class="vs-autoedit-asset"
              >
                <span class="vs-autoedit-asset-name">{{ item.name }}</span>
                <small>{{ formatBytes(item.size_bytes) }}</small>
              </el-checkbox>
            </el-checkbox-group>
          </div>
        </div>
        <div class="vs-autoedit-grid">
          <label class="vs-field">
            <span>镜头转场</span>
            <el-select v-model="autoEditTransition" :disabled="autoEditLoading">
              <el-option label="淡入 fade（推荐）" value="fade" />
              <el-option label="硬切 none" value="none" />
            </el-select>
          </label>
          <label class="vs-field">
            <span>原声音量（留空自动）</span>
            <el-input-number
              v-model="autoEditSourceVolume"
              :min="0"
              :max="1"
              :step="0.05"
              :precision="2"
              controls-position="right"
              :disabled="autoEditLoading"
              placeholder="自动"
            />
          </label>
          <label class="vs-field">
            <span>品牌包 / 片尾</span>
            <el-select v-model="autoEditBrandId" :disabled="autoEditLoading">
              <el-option v-for="opt in aiAutoBrandOptions" :key="opt.id" :label="opt.label" :value="opt.id" />
            </el-select>
          </label>
          <label class="vs-field">
            <span>配音音色</span>
            <el-select v-model="autoEditVoice" filterable :disabled="autoEditLoading">
              <el-option label="自动匹配音色（推荐）" value="auto" />
              <el-option label="不指定（沿用默认音色）" value="none" />
              <el-option
                v-for="voice in aiAutoVoiceOptions"
                :key="voice.id || voice.name"
                :label="voice.label || voice.name"
                :value="voice.id || voice.name"
              />
            </el-select>
          </label>
          <label class="vs-field">
            <span>背景音乐</span>
            <el-select v-model="autoEditBgm" :disabled="autoEditLoading">
              <el-option label="自动挑选 BGM（推荐）" value="auto" />
              <el-option label="不使用 BGM" value="none" />
              <el-option v-for="item in audioAssets" :key="item.name" :label="item.name" :value="item.name" />
            </el-select>
          </label>
        </div>
        <p class="vs-autoedit-hint">
          原声音量留空时：有口播的镜头自动静音原声（0），无口播且素材带音轨的镜头保留 25% 环境声；镜头素材不够长时会自动降速补齐，并在质量报告里提示循环/复用风险。
        </p>
        <div class="vs-ai-switches">
          <el-checkbox v-model="autoEditAutoRender" :disabled="autoEditLoading">
            粗剪完成后立即自动渲染并校验成片
          </el-checkbox>
        </div>
        <div v-if="autoEditError" class="vs-error-box">{{ autoEditError }}</div>
        <div class="vs-ai-tip">
          粗剪不会调用模型、不扣积分；同一素材可切出多个镜头窗口，系统优先使用不重复的素材片段，并跳过过暗、模糊、接近纯色的片段。
        </div>
      </div>
      <div class="vs-tool-footer">
        <el-button :disabled="autoEditLoading" @click="autoEditDialogVisible = false">返回编辑</el-button>
        <el-button
          type="primary"
          :icon="VideoPlay"
          :loading="autoEditLoading"
          :disabled="!videoAssets.length"
          @click="runAutoEdit"
        >
          {{ autoEditLoading ? '正在粗剪…' : autoEditAutoRender ? '粗剪并渲染成片' : '开始按脚本粗剪' }}
        </el-button>
      </div>
    </section>

    <!-- 视频质量检测报告 -->
    <section v-if="activeTool === 'quality'" class="vs-tool-panel">
      <div class="vs-quality-dialog">
        <div class="vs-quality-mode-tabs">
          <button
            type="button"
            class="vs-ai-mode-tab"
            :class="{ active: qualityMode === 'storyboard' }"
            @click="switchQualityMode('storyboard')"
          >
            成片前 · 脚本与素材评估
          </button>
          <button
            type="button"
            class="vs-ai-mode-tab"
            :class="{ active: qualityMode === 'rendered' }"
            @click="switchQualityMode('rendered')"
          >
            成片后 · 真实成片实测
          </button>
          <el-button
            size="small"
            text
            :icon="Refresh"
            :loading="qualityLoading"
            @click="fetchQualityReport(qualityMode)"
          >
            重新检测
          </el-button>
        </div>
        <div class="vs-ai-intro">
          <template v-if="qualityMode === 'storyboard'">
            从脚本策略、开头钩子、剪辑节奏、画面素材、声音配音、文案可读性、转化引导、合规与平台适配 8 个维度评估分镜好不好，并检查真实素材清晰度、亮度、是否循环与素材利用率。
          </template>
          <template v-else>
            对已渲染成片抽帧、检测镜头切换、音频电平与规格，再结合源分镜脚本给出综合评分；先看实测结果，再看脚本与转化短板。
          </template>
        </div>
        <div v-if="qualityError" class="vs-error-box">
          {{ qualityError }}
          <el-button v-if="qualityMode === 'rendered'" size="small" text type="primary" @click="qualityDialogVisible = false">
            返回去渲染
          </el-button>
        </div>
        <div v-else-if="qualityLoading && !qualityReport" class="vs-quality-loading">
          <el-icon class="is-loading"><Refresh /></el-icon>
          <span>{{ qualityMode === 'storyboard' ? '正在读取素材并评估脚本质量…' : '正在抽帧、测音频、分析镜头节奏…' }}</span>
        </div>
        <template v-else-if="qualityReport">
          <div class="vs-quality-hero" :class="qualityGradeClass(qualityReport.grade)">
            <div class="vs-quality-hero-score">
              <strong>{{ qualityReport.score }}</strong>
              <span>{{ qualityReport.grade }} 级 · {{ qualityReport.grade_label }}</span>
            </div>
            <div class="vs-quality-hero-main">
              <p>{{ qualityReport.summary }}</p>
              <div v-if="qualityMetricChips.length" class="vs-quality-chips">
                <span v-for="chip in qualityMetricChips" :key="chip">{{ chip }}</span>
              </div>
            </div>
          </div>

          <div v-if="qualityReport.top_actions.length" class="vs-quality-actions-card">
            <strong>优先改进</strong>
            <ol>
              <li v-for="(tip, idx) in qualityReport.top_actions" :key="idx">{{ tip }}</li>
            </ol>
          </div>

          <div class="vs-quality-dims">
            <div v-for="dim in qualityReport.dimensions" :key="dim.key" class="vs-quality-dim">
              <div class="vs-quality-dim-head">
                <strong>{{ dim.label }}</strong>
                <span :class="dim.score >= 85 ? 'good' : dim.score >= 70 ? 'ok' : 'warn'">{{ dim.score }}</span>
              </div>
              <div class="vs-quality-bar">
                <i :style="{ width: `${dim.score}%` }"></i>
              </div>
              <p>{{ dim.detail }}</p>
              <small v-for="(ev, idx) in dim.evidence || []" :key="idx">{{ ev }}</small>
            </div>
          </div>

          <div v-if="qualityReport.issues.length" class="vs-quality-issues">
            <strong>发现的问题（{{ qualityReport.issues.length }}）</strong>
            <ul>
              <li
                v-for="(issue, idx) in qualityReport.issues"
                :key="idx"
                :class="issue.severity"
              >
                <span class="vs-quality-issue-tag">{{ qualitySeverityLabel(issue.severity) }}</span>
                <div>
                  <p>{{ issue.text }}</p>
                  <small v-if="issue.advice">{{ issue.advice }}</small>
                </div>
              </li>
            </ul>
          </div>

          <div v-if="qualityReport.strengths.length" class="vs-quality-strengths">
            <strong>做得好的地方</strong>
            <div>
              <span v-for="(item, idx) in qualityReport.strengths" :key="idx">✓ {{ item }}</span>
            </div>
          </div>

          <div class="vs-quality-benchmark">
            <strong>参考标准</strong>
            <div>
              <span>平均单镜：{{ qualityReport.benchmark.avg_shot || '1.5~4.0 秒' }}</span>
              <span>首镜钩子：{{ qualityReport.benchmark.hook_seconds || '≤3.5 秒' }}</span>
              <span>总时长：{{ qualityReport.benchmark.duration || '8~35 秒' }}</span>
              <span>口播覆盖：{{ qualityReport.benchmark.voiceover_coverage || '≥80%' }}</span>
              <span>实拍占比：{{ qualityReport.benchmark.footage_ratio || '≥60%' }}</span>
              <span>口播语速：{{ qualityReport.benchmark.voiceover_cps || '2.5~6.0 字/秒' }}</span>
            </div>
          </div>
        </template>
      </div>
      <div class="vs-tool-footer">
        <el-button :disabled="optimizing" @click="qualityDialogVisible = false">返回编辑</el-button>
        <el-button
          v-if="qualityMode === 'storyboard'"
          type="primary"
          plain
          :icon="MagicStick"
          :loading="optimizing"
          :disabled="optimizing"
          @click="runAiFix"
        >
          AI 一键修复合规与文案
        </el-button>
      </div>
    </section>

    <!-- 工坊素材库 -->
    <section v-if="activeTool === 'assets'" class="vs-tool-panel">
      <div class="vs-asset-dialog">
        <div class="vs-asset-toolbar">
          <div class="vs-asset-tabs">
            <button
              v-for="tab in assetTabs"
              :key="tab.key"
              type="button"
              class="vs-asset-tab"
              :class="{ active: assetKindTab === tab.key }"
              @click="selectAssetTab(tab.key)"
            >
              {{ tab.label }}
              <span>{{ assetCounts[tab.key] || 0 }}</span>
            </button>
          </div>
          <el-input
            v-model="assetKeyword"
            size="small"
            clearable
            placeholder="搜索素材文件名"
            class="vs-asset-search"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <el-button type="primary" size="small" :icon="Upload" :loading="assetUploading" @click="triggerAssetUpload">
            上传{{ assetKindLabel(assetKindTab) }}
          </el-button>
          <input
            ref="assetFileInput"
            type="file"
            class="vs-asset-file-input"
            :accept="assetAccept"
            @change="onAssetFileChange"
          />
        </div>
        <p class="vs-asset-hint">
          素材保存到 config/video_render/assets/，可在分镜背景、Logo 与 BGM 下拉中直接选择；当前类型单文件不超过
          {{ currentAssetLimitLabel }}，同名文件会自动追加序号。
        </p>
        <div v-if="assetError" class="vs-error-box">{{ assetError }}</div>
        <div v-if="!filteredAssets.length" class="vs-asset-empty">
          <el-icon><FolderOpened /></el-icon>
          <strong>还没有{{ assetKindLabel(assetKindTab) }}素材</strong>
          <span>点击右上角「上传{{ assetKindLabel(assetKindTab) }}」，上传后即可在视频工坊里选择使用。</span>
        </div>
        <ul v-else class="vs-asset-list">
          <li v-for="item in filteredAssets" :key="item.name" class="vs-asset-item">
            <div class="vs-asset-icon">
              <el-icon v-if="item.kind === 'image'"><Picture /></el-icon>
              <el-icon v-else-if="item.kind === 'video'"><VideoCamera /></el-icon>
              <el-icon v-else><Tickets /></el-icon>
            </div>
            <div class="vs-asset-main">
              <strong>{{ item.name }}</strong>
              <span>
                {{ assetKindLabel(item.kind) }} · {{ formatBytes(item.size_bytes) }} ·
                {{ item.modified_at.replace('T', ' ') }}
              </span>
            </div>
            <el-button size="small" text :icon="DocumentCopy" @click="copyAssetName(item.name)">复制文件名</el-button>
            <el-button
              size="small"
              text
              type="danger"
              :icon="Delete"
              :loading="assetDeleting === item.name"
              @click="removeAsset(item)"
            >
              删除
            </el-button>
          </li>
        </ul>
      </div>
      <div class="vs-tool-footer">
        <el-button @click="assetDialogVisible = false">返回编辑</el-button>
      </div>
    </section>
    </div>
  </div>
</template>

<style scoped>
.video-studio-view .settings-inner.wide {
  max-width: 1560px;
}

/* 功能页内视图：保留页头，只切换下方内容，不再弹出二级弹窗 */
.page-actions :deep(.vs-nav-active) {
  border-color: var(--brand);
  color: var(--brand);
  background: var(--brand-soft);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--brand) 20%, transparent);
}

.page-actions :deep(.el-button--primary.vs-nav-active) {
  color: #fff;
  background: var(--brand);
}

.vs-tool-inner {
  padding-bottom: 8px;
}

.vs-tool-header {
  width: min(100%, 980px);
  margin: 0 auto 12px;
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.vs-tool-header-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.vs-tool-header-text strong {
  color: var(--text);
  font-size: 16px;
  line-height: 1.35;
}

.vs-tool-header-text span {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.vs-tool-panel {
  width: min(100%, 980px);
  margin: 0 auto;
  padding: 18px 20px;
  border: 1px solid var(--border-muted);
  border-radius: 16px;
  background: var(--panel);
  box-shadow: 0 10px 28px rgb(15 23 42 / 6%);
}

.vs-tool-panel .vs-matrix-body,
.vs-tool-panel .vs-history-body {
  max-height: none;
  overflow: visible;
  padding-right: 0;
}

.vs-tool-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--border-muted);
}

.vs-tool-footer :deep(.el-button + .el-button) {
  margin-left: 0;
}

.vs-status-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
  padding: 10px 14px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 12px;
  line-height: 1.5;
}

.vs-status-bar.warn {
  background: var(--warning-bg);
  color: var(--warning);
}

.vs-status-dot {
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--muted);
}

.vs-status-dot.ok {
  background: var(--success);
}

.vs-status-dot.bad {
  background: var(--danger);
}

.vs-revision-banner {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 14px;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--brand) 32%, var(--border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--brand) 6%, var(--panel));
}

.vs-revision-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 16px;
}

.vs-revision-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.vs-revision-title {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
  font-size: 12.5px;
}

.vs-revision-title strong {
  overflow-wrap: anywhere;
}

.vs-revision-warn {
  margin: 0;
  color: var(--warning);
  font-size: 11.5px;
  line-height: 1.5;
}

.vs-revision-feedback {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.vs-revision-feedback li {
  padding: 7px 9px;
  border: 1px solid var(--border-muted);
  border-radius: 8px;
  background: var(--panel);
  font-size: 11.5px;
  line-height: 1.5;
}

.vs-revision-feedback li > span {
  color: var(--brand);
  font-weight: 600;
}

.vs-revision-feedback li p {
  margin: 3px 0 0;
  overflow-wrap: anywhere;
}

.vs-revision-empty {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
}

.vs-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) clamp(316px, 25vw, 356px);
  grid-template-areas:
    'templates templates'
    'editor side';
  gap: 14px 16px;
  align-items: start;
}

.vs-panel {
  min-width: 0;
  padding: 14px;
  background: var(--panel);
  border: 1px solid var(--border-muted);
  border-radius: 14px;
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
}

.vs-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 13px;
}

.vs-muted {
  color: var(--muted);
  font-size: 12px;
}

.vs-template-panel {
  grid-area: templates;
  display: grid;
  grid-template-columns: auto 210px minmax(0, 1fr);
  align-items: center;
  gap: 8px 12px;
  padding: 10px 12px;
}

.vs-template-panel > .vs-panel-head {
  margin-bottom: 0;
  gap: 6px;
  white-space: nowrap;
}

.vs-template-search {
  margin-bottom: 0;
}

.vs-template-empty {
  grid-column: 3;
  padding: 8px 4px;
  color: var(--muted);
  font-size: 12px;
  text-align: left;
}

.vs-template-list {
  display: flex;
  flex-direction: row;
  gap: 8px;
  margin: 0;
  padding: 2px 2px 5px;
  list-style: none;
  overflow-x: auto;
  scrollbar-width: thin;
}

.vs-template-item {
  flex: 0 0 208px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  background: var(--app-bg);
  cursor: pointer;
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;
}

.vs-template-item:hover {
  border-color: var(--brand);
  transform: translateY(-1px);
}

.vs-template-item.active {
  border-color: var(--brand);
  box-shadow: 0 0 0 1px var(--brand);
  background: var(--brand-soft);
}

.vs-template-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 650;
}

.vs-template-meta {
  color: var(--muted);
  font-size: 11px;
  line-height: 1.4;
}

.vs-template-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.vs-template-flags {
  display: flex;
  gap: 6px;
  color: var(--brand);
  font-size: 11px;
}

.vs-editor-titlerow {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
  min-width: 0;
}

.vs-saved-hint {
  color: var(--success);
  font-size: 12px;
  font-weight: 500;
}

.vs-editor-panel {
  grid-area: editor;
}

.vs-meta-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1.25fr) 84px minmax(184px, 1fr);
  gap: 10px;
  align-items: end;
}

.vs-field-fps :deep(.el-input-number) {
  width: 100%;
}

.vs-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  font-size: 12px;
  color: var(--muted);
}

.vs-size-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.vs-size-row :deep(.el-input-number) {
  flex: 1;
  min-width: 0;
}

.vs-multiply {
  color: var(--muted);
}

.vs-aspect-buttons {
  display: flex;
  flex-wrap: nowrap;
  gap: 5px;
}

.vs-chip-btn {
  padding: 6px 8px;
  white-space: nowrap;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--panel);
  color: var(--text, inherit);
  font-size: 12px;
  line-height: 1.2;
  cursor: pointer;
  transition: all 0.16s ease;
}

.vs-chip-btn:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.vs-chip-btn.active {
  border-color: var(--brand);
  background: var(--brand);
  color: #fff;
}

.vs-global-collapse {
  margin-top: 12px;
  border-top: 1px solid var(--border-muted);
  border-bottom: none;
}

.vs-global-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.vs-scenes-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 10px;
  margin: 14px 0 8px;
  font-size: 13px;
}

.vs-scene-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.vs-scene-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--app-bg);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.vs-scene-card.active {
  border-color: var(--brand);
  box-shadow: 0 0 0 1px var(--brand);
  background: var(--panel);
}

.vs-scene-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.vs-drag-handle {
  cursor: grab;
  padding: 2px 4px;
  color: var(--muted);
  font-size: 14px;
  line-height: 1;
  user-select: none;
}

.vs-drag-handle:active {
  cursor: grabbing;
}

.vs-scene-index {
  font-size: 13px;
  font-weight: 650;
  white-space: nowrap;
}

.vs-duration-input {
  width: 96px;
}

.vs-bg-select {
  width: 108px;
}

.vs-transition-select {
  width: 120px;
}

.vs-scene-tools {
  display: flex;
  align-items: center;
  gap: 0;
  margin-left: auto;
}

.vs-scene-tools :deep(.el-button + .el-button) {
  margin-left: 0;
}

.vs-bg-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.vs-color-picker {
  flex: 0 0 auto;
  width: 36px;
  height: 32px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
  cursor: pointer;
}

.vs-scene-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.vs-voice-option {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 2px 0;
  line-height: 1.35;
}

.vs-voice-option span {
  font-size: 12.5px;
}

.vs-voice-option small {
  color: var(--muted);
  font-size: 10.5px;
}

.vs-field-hint {
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1.4;
}

.vs-voice-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 160px;
  gap: 8px;
  align-items: start;
}

.vs-add-scene {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  margin-top: 10px;
  padding: 10px;
  border: 1px dashed var(--border);
  border-radius: 12px;
  background: transparent;
  color: var(--brand);
  font-size: 13px;
  cursor: pointer;
  transition: border-color 0.16s ease, background 0.16s ease;
}

.vs-add-scene:hover {
  border-color: var(--brand);
  background: var(--brand-soft);
}

.vs-side-col {
  grid-area: side;
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
  position: sticky;
  top: 12px;
  max-height: calc(100vh - 24px);
  overflow-y: auto;
  padding: 1px 2px 1px 1px;
  scrollbar-width: thin;
}

.vs-preview-controls {
  display: flex;
  align-items: center;
  gap: 2px;
}

.vs-phone-wrap {
  display: flex;
  justify-content: center;
  padding: 4px 0 2px;
}

.vs-phone {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  width: auto;
  max-width: 100%;
  max-height: 300px;
  height: 300px;
  overflow: hidden;
  border-radius: 20px;
  border: 5px solid #0f172a;
  background: #101828;
  box-shadow: 0 12px 30px rgba(15, 23, 42, 0.22);
  color: #fff;
  text-align: center;
}

.vs-phone-topbar {
  position: absolute;
  top: 8px;
  left: 8px;
  right: 8px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 10px;
  opacity: 0.9;
}

.vs-phone-badge {
  padding: 2px 6px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.45);
}

.vs-phone-time {
  margin-left: auto;
  padding: 2px 6px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.45);
  font-variant-numeric: tabular-nums;
}

.vs-phone-title {
  padding: 0 14px;
  font-size: 20px;
  font-weight: 800;
  line-height: 1.3;
  text-shadow: 0 2px 6px rgba(0, 0, 0, 0.55);
  overflow-wrap: anywhere;
}

.vs-phone-subtitle {
  position: absolute;
  left: 10%;
  right: 10%;
  bottom: 17%;
  padding: 6px 8px;
  border-radius: 8px;
  background: rgba(0, 0, 0, 0.52);
  font-size: 11px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.vs-phone-bg-label {
  position: absolute;
  left: 8px;
  bottom: 6px;
  max-width: 80%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 9px;
  color: rgba(255, 255, 255, 0.55);
}

.vs-preview-dots {
  display: flex;
  justify-content: center;
  gap: 6px;
  margin-top: 10px;
}

.vs-dot {
  width: 8px;
  height: 8px;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: var(--border);
  cursor: pointer;
  transition: width 0.18s ease, background 0.18s ease;
}

.vs-dot.active {
  width: 20px;
  border-radius: 999px;
  background: var(--brand);
}

.vs-platform-select {
  width: 160px;
  max-width: 100%;
}

.vs-preflight-panel .vs-panel-head {
  flex-wrap: wrap;
  row-gap: 6px;
}

.vs-preflight-panel .vs-panel-head strong {
  white-space: nowrap;
}

.vs-platform-notes {
  margin: 0 0 10px;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.55;
}

.vs-preflight-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.vs-dirty-hint {
  color: var(--warning);
  font-size: 11px;
}

.vs-error-box {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--danger-bg);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.vs-preflight-result {
  margin-top: 12px;
}

.vs-preflight-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.vs-score-badge {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 64px;
  height: 64px;
  border-radius: 16px;
  background: var(--app-bg);
  border: 1px solid var(--border-muted);
  flex: 0 0 auto;
}

.vs-score-badge strong {
  font-size: 22px;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}

.vs-score-badge span {
  font-size: 10px;
  color: var(--muted);
}

.vs-score-badge.good strong {
  color: var(--success);
}

.vs-score-badge.warn strong {
  color: var(--warning);
}

.vs-score-badge.bad strong {
  color: var(--danger);
}

.vs-preflight-verdict {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.vs-preflight-verdict strong {
  font-size: 13px;
  line-height: 1.45;
}

.vs-preflight-verdict span {
  color: var(--muted);
  font-size: 11px;
}

.vs-check-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 12px 0 0;
  padding: 0;
  list-style: none;
}

.vs-check-list li {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 12px;
  line-height: 1.45;
}

.vs-check-list li .el-icon {
  flex: 0 0 auto;
  margin-top: 2px;
  font-size: 14px;
}

.vs-check-list li.ok .el-icon {
  color: var(--success);
}

.vs-check-list li.warn .el-icon,
.vs-check-list li.warn strong {
  color: var(--warning);
}

.vs-check-list li.error .el-icon,
.vs-check-list li.error strong {
  color: var(--danger);
}

.vs-check-list strong {
  display: block;
  font-size: 12px;
  font-weight: 650;
  color: var(--text, inherit);
}

.vs-check-list p {
  margin: 1px 0 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.vs-compliance-hits {
  margin-top: 12px;
  padding: 10px;
  border-radius: 10px;
  background: var(--danger-bg);
  color: var(--danger);
  font-size: 12px;
}

.vs-compliance-hits ul {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
}

.vs-compliance-hits li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 6px;
  line-height: 1.5;
}

.vs-hit-where,
.vs-hit-tip {
  color: var(--muted);
  font-size: 11px;
}

.vs-hit-word {
  font-weight: 700;
}

.vs-render-block {
  margin-bottom: 10px;
}

.vs-render-label {
  margin-bottom: 6px;
  color: var(--muted);
  font-size: 12px;
}

.vs-variant-group {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.vs-render-btn {
  width: 100%;
}

.vs-render-result {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border-muted);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.vs-render-result-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 8px;
  font-size: 12px;
}

.vs-render-result-head > span {
  color: var(--muted);
  font-size: 11px;
}

.vs-render-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 5px;
  padding: 8px 10px;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  background: var(--app-bg);
}

.vs-render-item-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.vs-render-item-main strong {
  overflow-wrap: anywhere;
}

.vs-render-status {
  font-size: 11px;
  font-weight: 600;
}

.vs-render-status.ok {
  color: var(--success);
}

.vs-render-status.bad {
  color: var(--danger);
}

.vs-render-meta {
  margin: 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.45;
}

.vs-render-error-text {
  margin: 0;
  color: var(--danger);
  font-size: 11px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.vs-matrix-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 68vh;
  overflow: auto;
}

.vs-matrix-row {
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr);
  gap: 12px;
}

.vs-placeholder-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  min-height: 28px;
  align-items: center;
}

.vs-matrix-csv-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  line-height: 1.45;
}

.vs-matrix-summary {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 10px;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.45;
}

.vs-matrix-summary .bad {
  color: var(--danger);
}

.vs-result-head-actions {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 6px;
}

.vs-render-result-head > span,
.vs-result-head-actions > span {
  color: var(--muted);
  font-size: 11px;
}

/* ---------------- 审片与版本弹窗 ---------------- */
.vs-history-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 72vh;
  overflow: auto;
  padding-right: 2px;
}

.vh-tabs {
  display: inline-flex;
  align-self: flex-start;
  gap: 3px;
  padding: 3px;
  border: 1px solid var(--border-muted);
  border-radius: 999px;
  background: var(--app-bg);
}

.vh-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.18s ease, color 0.18s ease, box-shadow 0.18s ease;
}

.vh-tab:hover {
  color: var(--text, inherit);
}

.vh-tab.active {
  background: var(--panel);
  color: var(--brand);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.1);
}

.vh-tab-badge {
  min-width: 16px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--brand);
  color: #fff;
  font-size: 10px;
  line-height: 16px;
  text-align: center;
}

.vh-tab-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.vh-job-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.vh-select-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  flex: 1 1 240px;
  min-width: 200px;
  color: var(--muted);
  font-size: 11.5px;
}

.vh-select-field.vh-grow {
  flex: 1 1 340px;
}

.vh-job-bar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.vh-tip {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.55;
}

.vh-loading,
.vh-empty {
  padding: 26px 14px;
  text-align: center;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.vh-empty.small {
  padding: 14px 10px;
  border: 1px dashed var(--border);
  border-radius: 10px;
}

.vh-error-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.vh-error-row .vs-error-box {
  flex: 1;
  margin-top: 0;
}

.vh-compare-summary {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--app-bg);
}

.vh-compare-summary .el-icon {
  flex: none;
  font-size: 20px;
  color: var(--warning);
}

.vh-compare-summary.same .el-icon {
  color: var(--success);
}

.vh-compare-summary > div {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.vh-compare-summary strong {
  font-size: 13px;
}

.vh-compare-summary span {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.45;
}

.vh-compare-item {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--panel);
}

.vh-compare-item-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 12px;
}

.vh-compare-item-head strong {
  font-size: 13px;
  overflow-wrap: anywhere;
}

.vh-compare-item-head span {
  color: var(--muted);
  font-size: 11px;
  overflow-wrap: anywhere;
}

.vh-compare-item-head .vh-new-tag {
  color: var(--success);
  font-weight: 600;
}

.vh-compare-item-head .vh-removed-tag {
  color: var(--danger);
  font-weight: 600;
}

.vh-diff-list {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  overflow: hidden;
}

.vh-diff-row {
  display: grid;
  grid-template-columns: 66px 92px minmax(0, 1fr) 18px minmax(0, 1fr);
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  font-size: 12px;
  line-height: 1.45;
}

.vh-diff-row + .vh-diff-row {
  border-top: 1px solid var(--border-muted);
}

.vh-diff-where {
  color: var(--muted);
  font-size: 11px;
}

.vh-diff-label {
  font-weight: 600;
}

.vh-diff-before {
  color: var(--muted);
  overflow-wrap: anywhere;
  text-decoration: line-through;
  text-decoration-color: color-mix(in srgb, var(--muted) 45%, transparent);
}

.vh-diff-arrow {
  color: var(--muted);
  text-align: center;
}

.vh-diff-after {
  color: var(--brand);
  font-weight: 600;
  overflow-wrap: anywhere;
}

.vh-no-diff {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.vh-perf-compare {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  padding: 10px;
  border-radius: 10px;
  background: var(--app-bg);
}

.vh-perf-side {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--border-muted);
  border-radius: 8px;
  background: var(--panel);
}

.vh-perf-side-label {
  color: var(--muted);
  font-size: 10.5px;
}

.vh-perf-side strong {
  font-size: 12px;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.vh-perf-side small {
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1.4;
}

.vh-perf-delta {
  grid-column: 1 / -1;
  color: var(--brand);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.5;
}

.vh-perf-delta.muted {
  color: var(--muted);
  font-weight: 400;
}

.vh-muted {
  color: var(--muted);
  font-size: 11px;
  font-weight: 400;
}

.vh-share-form,
.vh-perf-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--app-bg);
}

.vh-section-title {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 10px;
  font-size: 12.5px;
  font-weight: 650;
}

.vh-history-title {
  margin-top: 2px;
}

.vh-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.vh-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  color: var(--muted);
  font-size: 11.5px;
}

.vh-field.vh-span-2 {
  grid-column: span 2;
}

.vh-field .el-input-number,
.vh-field .el-date-picker,
.vh-number-input {
  width: 100%;
}

.vh-form-actions {
  display: flex;
  justify-content: flex-end;
}

.vh-created-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--success) 40%, var(--border));
  border-radius: 10px;
  background: color-mix(in srgb, var(--success) 7%, var(--panel));
}

.vh-created-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}

.vh-created-title .el-icon {
  color: var(--success);
}

.vh-created-url {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.vh-created-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.vh-share-list,
.vh-perf-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.vh-share-card,
.vh-perf-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--panel);
}

.vh-share-card.inactive {
  opacity: 0.72;
}

.vh-share-card-head,
.vh-perf-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.vh-share-card-title,
.vh-perf-card-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 12.5px;
}

.vh-share-card-title strong,
.vh-perf-card-title strong {
  font-size: 13px;
  overflow-wrap: anywhere;
}

.vh-share-card-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.vh-share-note {
  margin: 0;
  color: var(--text, inherit);
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.vh-share-meta,
.vh-perf-card-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  color: var(--muted);
  font-size: 11px;
}

.vh-share-url {
  margin: 0;
  padding: 6px 8px;
  border-radius: 8px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 11px;
  overflow-wrap: anywhere;
}

.vh-feedback-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 8px;
  border-top: 1px dashed var(--border-muted);
}

.vh-feedback-item {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--app-bg);
  font-size: 12px;
  line-height: 1.55;
}

.vh-feedback-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.vh-feedback-head span {
  color: var(--muted);
  font-size: 10.5px;
}

.vh-feedback-item p {
  margin: 4px 0 0;
  overflow-wrap: anywhere;
}

.vh-metric-preview {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 6px;
}

.vh-metric-preview.compact {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.vh-metric-card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px;
  border: 1px solid var(--border-muted);
  border-radius: 9px;
  background: var(--panel);
}

.vh-metric-card span {
  color: var(--muted);
  font-size: 10.5px;
}

.vh-metric-card strong {
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.vh-summary-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 11.5px;
}

.vh-summary-strip strong {
  color: var(--text, inherit);
  font-variant-numeric: tabular-nums;
}

.vh-perf-note {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.vh-insights-intro {
  display: flex;
  flex-direction: column;
  gap: 3px;
  flex: 1 1 320px;
  min-width: 0;
  font-size: 12.5px;
}

.vh-insights-intro strong {
  font-size: 13px;
}

.vh-metric-preview.vh-insights-summary {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.vh-insights-highlights {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.vh-highlight-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--panel);
}

.vh-highlight-card.best {
  border-color: color-mix(in srgb, var(--success) 38%, var(--border));
  background: color-mix(in srgb, var(--success) 5%, var(--panel));
}

.vh-highlight-card.worst {
  border-color: color-mix(in srgb, var(--warning) 42%, var(--border));
  background: color-mix(in srgb, var(--warning) 5%, var(--panel));
}

.vh-highlight-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--muted);
  font-size: 11px;
}

.vh-highlight-card > strong {
  font-size: 13px;
  overflow-wrap: anywhere;
}

.vh-highlight-card small {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.vh-suggestion-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.vh-suggestion-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--border-muted);
  border-radius: 11px;
  background: var(--panel);
}

.vh-suggestion-item.good {
  border-left: 3px solid var(--success);
}

.vh-suggestion-item.warn {
  border-left: 3px solid var(--warning);
}

.vh-suggestion-item.danger {
  border-left: 3px solid var(--danger);
}

.vh-suggestion-item.info {
  border-left: 3px solid var(--brand);
}

.vh-suggestion-item .el-tag {
  flex: none;
  margin-top: 1px;
}

.vh-suggestion-item > div {
  min-width: 0;
}

.vh-suggestion-item strong {
  display: block;
  font-size: 12.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.vh-suggestion-item p {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.vh-rank-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.vh-rank-item {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border-muted);
  border-radius: 11px;
  background: var(--panel);
}

.vh-rank-badge {
  flex: none;
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.vh-rank-badge.top {
  background: var(--brand);
  color: #fff;
}

.vh-rank-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.vh-rank-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 7px;
  font-size: 12.5px;
}

.vh-rank-title strong {
  overflow-wrap: anywhere;
}

.vh-rank-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  color: var(--muted);
  font-size: 11.5px;
}

.vh-rank-metrics strong {
  color: var(--text, inherit);
  font-variant-numeric: tabular-nums;
}

.vh-rank-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 10px;
  color: var(--muted);
  font-size: 10.5px;
  overflow-wrap: anywhere;
}

.vh-group-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.vh-group-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--app-bg);
}

.vh-group-row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--panel);
}

.vh-group-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  overflow-wrap: anywhere;
}

@media (min-width: 1241px) and (max-width: 1410px) {
  .vs-meta-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    grid-template-areas:
      'name size size'
      'fps aspects aspects';
  }

  .vs-field-name {
    grid-area: name;
  }

  .vs-meta-grid > .vs-field:nth-child(2) {
    grid-area: size;
  }

  .vs-field-fps {
    grid-area: fps;
  }

  .vs-field-aspects {
    grid-area: aspects;
  }

  .vs-field-fps :deep(.el-input-number) {
    width: 120px;
  }
}

@media (max-width: 1240px) {
  .vs-layout {
    grid-template-columns: minmax(0, 1fr);
    grid-template-areas:
      'templates'
      'editor'
      'side';
  }

  .vs-side-col {
    position: static;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    align-items: start;
    max-height: none;
    overflow: visible;
    padding: 0;
  }
}

@media (max-width: 900px) {
  .vs-layout {
    grid-template-columns: minmax(0, 1fr);
  }

  .vs-template-panel {
    grid-template-columns: minmax(0, 1fr);
    align-items: stretch;
  }

  .vs-template-empty {
    grid-column: 1;
  }

  .vs-template-item {
    flex-basis: 200px;
  }

  .vs-meta-grid,
  .vs-global-grid,
  .vs-scene-fields,
  .vs-voice-row,
  .vs-matrix-row {
    grid-template-columns: minmax(0, 1fr);
  }

  .vs-scene-tools {
    margin-left: 0;
  }

  .vs-side-col {
    display: flex;
  }

  .vh-form-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .vh-field.vh-span-2 {
    grid-column: auto;
  }

  .vh-perf-compare {
    grid-template-columns: minmax(0, 1fr);
  }

  .vh-metric-preview,
  .vh-metric-preview.compact {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .vh-diff-row {
    grid-template-columns: 56px 80px minmax(0, 1fr) 14px minmax(0, 1fr);
    padding: 7px 8px;
    font-size: 11.5px;
  }

  .vs-revision-banner {
    flex-wrap: wrap;
  }

  .vh-job-bar-actions {
    flex-wrap: wrap;
  }

  .vh-metric-preview.vh-insights-summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .vh-insights-highlights,
  .vh-group-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

/* ---------------- 第五阶段：AI 分镜 / 素材库 / 品牌包 ---------------- */
.vs-btn-count {
  margin-left: 5px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--border-muted, rgba(148, 163, 184, 0.22));
  font-size: 10px;
  line-height: 16px;
  font-variant-numeric: tabular-nums;
}

.vs-ai-banner {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 12px;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--brand) 35%, var(--border));
  border-radius: 12px;
  background: color-mix(in srgb, var(--brand) 8%, var(--panel));
}

.vs-ai-banner-icon {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  flex: none;
  border-radius: 8px;
  background: color-mix(in srgb, var(--brand) 18%, transparent);
  color: var(--brand);
}

.vs-ai-banner-body {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  line-height: 1.55;
}

.vs-ai-banner-body strong {
  display: block;
  margin-bottom: 2px;
  color: var(--text, inherit);
  font-size: 12.5px;
}

.vs-ai-banner-body ul {
  margin: 0;
  padding-left: 16px;
  color: var(--muted);
}

.vs-link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: var(--brand);
  font-size: inherit;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.vs-link-btn:hover {
  opacity: 0.82;
}

.vs-brand-block {
  margin-top: 14px;
  padding: 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--panel);
}

.vs-brand-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.vs-brand-title,
.vs-outro-title {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.vs-brand-title strong,
.vs-outro-title strong {
  font-size: 13px;
}

.vs-brand-preset-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}

.vs-brand-preset-row :deep(.el-select) {
  flex: 1;
  min-width: 0;
}

.vs-brand-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-top: 10px;
}

.vs-field-wide {
  grid-column: 1 / -1;
}

.vs-color-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.vs-color-picker {
  width: 34px;
  height: 32px;
  flex: none;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--panel);
  cursor: pointer;
}

.vs-outro-block {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--border-muted);
}

.vs-phone-logo {
  position: absolute;
  z-index: 2;
  top: 10%;
  left: 5%;
  padding: 3px 6px;
  border: 1px dashed rgba(255, 255, 255, 0.72);
  border-radius: 5px;
  background: rgba(0, 0, 0, 0.34);
  font-size: 8px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

.vs-phone-logo.pos-top-right {
  left: auto;
  right: 5%;
}

.vs-phone-logo.pos-bottom-left {
  top: auto;
  bottom: 12%;
}

.vs-phone-logo.pos-bottom-right {
  top: auto;
  bottom: 12%;
  left: auto;
  right: 5%;
}

.vs-phone-watermark {
  position: absolute;
  z-index: 2;
  top: 10%;
  left: 50%;
  max-width: 56%;
  transform: translateX(-50%);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.22);
  font-size: 8px;
  opacity: 0.7;
}

.vs-phone-disclaimer {
  position: absolute;
  z-index: 2;
  left: 5%;
  right: 5%;
  bottom: 3%;
  font-size: 7px;
  line-height: 1.3;
  color: rgba(255, 255, 255, 0.82);
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.7);
  overflow-wrap: anywhere;
}

.vs-phone-outro-badge {
  position: absolute;
  z-index: 2;
  top: 24px;
  right: 8px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(37, 99, 235, 0.85);
  font-size: 8px;
}

.vs-bg-asset-select {
  flex: 1;
  min-width: 0;
}

.vs-ai-dialog,
.vs-asset-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.vs-ai-intro {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.vs-ai-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.vs-ai-error {
  margin: 0;
}

.vs-ai-tip {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.6;
}

.vs-asset-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.vs-asset-tabs {
  display: flex;
  gap: 4px;
  padding: 3px;
  border-radius: 10px;
  background: var(--app-bg);
}

.vs-asset-tab {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 11px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.16s ease;
}

.vs-asset-tab span {
  padding: 0 5px;
  border-radius: 999px;
  background: var(--border-muted, rgba(148, 163, 184, 0.18));
  font-size: 10px;
  line-height: 15px;
  font-variant-numeric: tabular-nums;
}

.vs-asset-tab.active {
  background: var(--panel);
  color: var(--text, inherit);
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.08);
  font-weight: 600;
}

.vs-asset-search {
  flex: 1;
  min-width: 140px;
}

.vs-asset-file-input {
  display: none;
}

.vs-asset-hint {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.6;
}

.vs-asset-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  padding: 28px 16px;
  border: 1px dashed var(--border);
  border-radius: 12px;
  color: var(--muted);
  text-align: center;
  font-size: 12px;
}

.vs-asset-empty .el-icon {
  font-size: 24px;
  opacity: 0.65;
}

.vs-asset-empty strong {
  color: var(--text, inherit);
  font-size: 13px;
}

.vs-asset-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 360px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.vs-asset-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 10px;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  background: var(--panel);
}

.vs-asset-icon {
  display: grid;
  place-items: center;
  width: 32px;
  height: 32px;
  flex: none;
  border-radius: 8px;
  background: color-mix(in srgb, var(--brand) 10%, var(--app-bg));
  color: var(--brand);
}

.vs-asset-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.vs-asset-main strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
}

.vs-asset-main span {
  color: var(--muted);
  font-size: 11px;
}

@media (max-width: 900px) {
  .vs-brand-grid,
  .vs-ai-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .vs-brand-grid,
  .vs-ai-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .vs-brand-preset-row,
  .vs-asset-toolbar {
    flex-wrap: wrap;
  }

  .vs-asset-item {
    flex-wrap: wrap;
  }
}

/* 第六阶段：AI 一键成片 / AI 优化 / 合规修复 */
.vs-scenes-head {
  align-items: center;
}

.vs-scenes-head-main {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
  min-width: 0;
}

.vs-preflight-ai-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px dashed color-mix(in srgb, var(--brand) 32%, var(--border-muted));
  border-radius: 10px;
  background: color-mix(in srgb, var(--brand) 6%, var(--app-bg));
}

.vs-preflight-ai-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.vs-preflight-ai-text strong {
  font-size: 12.5px;
}

.vs-preflight-ai-text span {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.vs-ai-mode-tabs {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  padding: 4px;
  border-radius: 12px;
  background: var(--app-bg);
}

.vs-ai-mode-tab {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: var(--muted);
  text-align: left;
  cursor: pointer;
  transition: all 0.18s ease;
}

.vs-ai-mode-tab .el-icon {
  margin-top: 2px;
  font-size: 16px;
}

.vs-ai-mode-tab div {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.vs-ai-mode-tab strong {
  color: var(--text, inherit);
  font-size: 13px;
}

.vs-ai-mode-tab span {
  font-size: 11px;
  line-height: 1.45;
}

.vs-ai-mode-tab:hover:not(:disabled) {
  color: var(--text, inherit);
}

.vs-ai-mode-tab.active {
  background: var(--panel);
  color: var(--brand);
  border-color: color-mix(in srgb, var(--brand) 24%, transparent);
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
}

.vs-ai-mode-tab:disabled {
  cursor: not-allowed;
  opacity: 0.7;
}

.vs-ai-samples {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.vs-ai-sample {
  max-width: 100%;
  padding: 4px 9px;
  border: 1px solid var(--border-muted);
  border-radius: 999px;
  background: var(--panel);
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition: all 0.16s ease;
}

.vs-ai-sample:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--brand) 40%, var(--border-muted));
  background: color-mix(in srgb, var(--brand) 6%, var(--panel));
  color: var(--brand);
}

.vs-ai-sample:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.vs-ai-auto-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.vs-ai-switches {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 18px;
}

.vs-ai-switch {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
}

.vs-ai-switch span {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.vs-ai-switch strong {
  font-size: 12.5px;
}

.vs-ai-switch small {
  color: var(--muted);
  font-size: 11px;
}

.vs-ai-progress {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--brand) 22%, var(--border-muted));
  border-radius: 12px;
  background: linear-gradient(
    135deg,
    color-mix(in srgb, var(--brand) 8%, var(--app-bg)),
    var(--app-bg)
  );
}

.vs-ai-progress-head {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--brand);
  font-size: 12.5px;
}

.vs-ai-progress-head strong {
  color: var(--text, inherit);
  font-weight: 600;
}

.vs-ai-progress-spinner {
  width: 14px;
  height: 14px;
  flex: none;
  border: 2px solid color-mix(in srgb, var(--brand) 25%, transparent);
  border-top-color: var(--brand);
  border-radius: 50%;
  animation: vs-ai-spin 0.8s linear infinite;
}

@keyframes vs-ai-spin {
  to {
    transform: rotate(360deg);
  }
}

.vs-ai-progress-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.5;
}

.vs-ai-progress-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  opacity: 0.62;
  transition: all 0.2s ease;
}

.vs-ai-progress-list li::before {
  content: '';
  width: 5px;
  height: 5px;
  flex: none;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.6;
}

.vs-ai-progress-list li.done {
  opacity: 0.8;
}

.vs-ai-progress-list li.active {
  color: var(--text, inherit);
  font-weight: 600;
  opacity: 1;
}

.vs-ai-progress-list li.active::before {
  background: var(--brand);
  opacity: 1;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--brand) 18%, transparent);
}

.vs-optimize-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.vs-optimize-hits {
  padding: 9px 11px;
  border-radius: 10px;
  background: color-mix(in srgb, #f59e0b 9%, var(--app-bg));
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.vs-optimize-hits span {
  margin-right: 4px;
  color: #b45309;
  font-weight: 600;
}

.vs-optimize-hits small {
  display: block;
  margin-top: 4px;
  font-size: 11px;
}

/* ---------------- 第七阶段：拍摄脚本 / 剪辑参数 / 粗剪 / 质量报告 ---------------- */
.vs-script-card {
  margin-bottom: 14px;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--card);
  box-shadow: 0 6px 18px rgb(15 23 42 / 4%);
}

.vs-script-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.vs-script-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
}

.vs-script-title strong {
  font-size: 15px;
}

.vs-script-title span {
  font-size: 12px;
}

.vs-script-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.vs-script-hint {
  margin: 8px 0 12px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.vs-script-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px 12px;
}

.vs-script-grid .vs-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.vs-script-grid .vs-field > span {
  color: var(--muted);
  font-size: 12px;
}

.vs-script-grid .vs-field-wide {
  grid-column: 1 / -1;
}

.vs-edit-row {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px dashed color-mix(in srgb, var(--primary, #2563eb) 35%, var(--border));
  border-radius: 10px;
  background: color-mix(in srgb, var(--primary, #2563eb) 4%, var(--app-bg));
}

.vs-edit-row-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--primary, #2563eb);
}

.vs-edit-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
}

.vs-edit-field em {
  font-style: normal;
  font-size: 11px;
}

.vs-edit-field :deep(.el-input-number) {
  width: 104px;
}

.vs-scene-script {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}

.vs-scene-script-title {
  margin-bottom: 6px;
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
}

.vs-scene-script-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px 8px;
}

.vs-scene-script-grid :deep(.el-input:nth-child(5)) {
  grid-column: span 2;
}

.vs-quality-brief {
  margin: 10px 0 4px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--border);
  background: color-mix(in srgb, var(--muted) 6%, var(--app-bg));
}

.vs-quality-brief.good {
  border-color: color-mix(in srgb, #16a34a 35%, var(--border));
  background: color-mix(in srgb, #16a34a 6%, var(--app-bg));
}

.vs-quality-brief.warn {
  border-color: color-mix(in srgb, #f59e0b 35%, var(--border));
  background: color-mix(in srgb, #f59e0b 6%, var(--app-bg));
}

.vs-quality-brief.bad {
  border-color: color-mix(in srgb, #dc2626 35%, var(--border));
  background: color-mix(in srgb, #dc2626 6%, var(--app-bg));
}

.vs-quality-brief-head {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.vs-quality-score {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 68px;
  min-height: 62px;
  border-radius: 10px;
  background: var(--card);
  border: 1px solid var(--border);
}

.vs-quality-score strong {
  font-size: 26px;
  line-height: 1.05;
  color: var(--text);
}

.vs-quality-score span {
  font-size: 10px;
  color: var(--muted);
  white-space: nowrap;
}

.vs-quality-summary {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.vs-quality-summary > strong {
  font-size: 12px;
  line-height: 1.55;
  color: var(--text);
}

.vs-quality-mini-bars {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 10px;
}

.vs-quality-mini-bars > span {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10px;
  color: var(--muted);
}

.vs-quality-mini-bars em {
  font-style: normal;
  white-space: nowrap;
}

.vs-quality-mini-bars i {
  display: inline-block;
  width: 34px;
  height: 4px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--muted) 18%, transparent);
  overflow: hidden;
}

.vs-quality-mini-bars b {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: linear-gradient(90deg, #2563eb, #0ea5e9);
}

.vs-autoedit-dialog,
.vs-quality-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.vs-autoedit-warn {
  padding: 9px 11px;
  border-radius: 10px;
  background: color-mix(in srgb, #f59e0b 10%, var(--app-bg));
  color: #92400e;
  font-size: 12px;
  line-height: 1.65;
}

.vs-autoedit-block {
  padding: 11px 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--card);
}

.vs-autoedit-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.vs-autoedit-head > div:first-child {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.vs-autoedit-head strong {
  font-size: 13px;
}

.vs-autoedit-head .vs-muted {
  font-size: 11px;
}

.vs-autoedit-head-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}

.vs-autoedit-search {
  width: 170px;
}

.vs-autoedit-empty {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 14px;
  border: 1px dashed var(--border);
  border-radius: 10px;
  color: var(--muted);
  font-size: 12px;
}

.vs-autoedit-assets {
  max-height: 190px;
  overflow-y: auto;
  padding: 2px;
}

.vs-autoedit-assets :deep(.el-checkbox-group) {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}

.vs-autoedit-assets :deep(.vs-autoedit-asset) {
  margin-right: 0;
  height: auto;
  min-height: 34px;
  padding: 6px 10px;
  border-radius: 8px;
}

.vs-autoedit-assets :deep(.el-checkbox__label) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  width: 100%;
}

.vs-autoedit-asset-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
}

.vs-autoedit-asset small {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10px;
}

.vs-autoedit-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px 12px;
}

.vs-autoedit-grid .vs-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.vs-autoedit-grid .vs-field > span {
  color: var(--muted);
  font-size: 12px;
}

.vs-autoedit-hint {
  margin: -2px 0 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.65;
}

.vs-quality-mode-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.vs-quality-mode-tabs .vs-ai-mode-tab {
  flex: 0 0 auto;
  padding: 6px 12px;
}

.vs-quality-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 150px;
  color: var(--muted);
  font-size: 13px;
}

.vs-quality-hero {
  display: flex;
  gap: 14px;
  align-items: center;
  padding: 14px;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: color-mix(in srgb, var(--muted) 6%, var(--app-bg));
}

.vs-quality-hero.good {
  border-color: color-mix(in srgb, #16a34a 35%, var(--border));
  background: linear-gradient(135deg, color-mix(in srgb, #16a34a 10%, var(--app-bg)), var(--app-bg));
}

.vs-quality-hero.ok {
  border-color: color-mix(in srgb, #0ea5e9 35%, var(--border));
  background: linear-gradient(135deg, color-mix(in srgb, #0ea5e9 10%, var(--app-bg)), var(--app-bg));
}

.vs-quality-hero.warn {
  border-color: color-mix(in srgb, #f59e0b 38%, var(--border));
  background: linear-gradient(135deg, color-mix(in srgb, #f59e0b 10%, var(--app-bg)), var(--app-bg));
}

.vs-quality-hero.bad {
  border-color: color-mix(in srgb, #dc2626 38%, var(--border));
  background: linear-gradient(135deg, color-mix(in srgb, #dc2626 9%, var(--app-bg)), var(--app-bg));
}

.vs-quality-hero-score {
  flex: 0 0 auto;
  width: 92px;
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 8px 6px;
  border-radius: 12px;
  background: var(--card);
  border: 1px solid var(--border);
}

.vs-quality-hero-score strong {
  font-size: 38px;
  line-height: 1.05;
  font-weight: 800;
  letter-spacing: -0.02em;
}

.vs-quality-hero-score span {
  margin-top: 3px;
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
}

.vs-quality-hero-main {
  flex: 1;
  min-width: 0;
}

.vs-quality-hero-main p {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.65;
  color: var(--text);
}

.vs-quality-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.vs-quality-chips span {
  padding: 3px 8px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--muted) 12%, var(--card));
  color: var(--muted);
  font-size: 11px;
}

.vs-quality-actions-card {
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid color-mix(in srgb, #2563eb 25%, var(--border));
  background: color-mix(in srgb, #2563eb 5%, var(--app-bg));
}

.vs-quality-actions-card strong {
  font-size: 12px;
}

.vs-quality-actions-card ol {
  margin: 6px 0 0;
  padding-left: 18px;
  color: var(--text);
  font-size: 12px;
  line-height: 1.75;
}

.vs-quality-dims {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.vs-quality-dim {
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--card);
}

.vs-quality-dim-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.vs-quality-dim-head strong {
  font-size: 12px;
}

.vs-quality-dim-head span {
  font-size: 14px;
  font-weight: 700;
}

.vs-quality-dim-head span.good {
  color: #16a34a;
}

.vs-quality-dim-head span.ok {
  color: #0284c7;
}

.vs-quality-dim-head span.warn {
  color: #d97706;
}

.vs-quality-bar {
  height: 4px;
  margin: 6px 0 5px;
  border-radius: 99px;
  background: color-mix(in srgb, var(--muted) 15%, transparent);
  overflow: hidden;
}

.vs-quality-bar i {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: linear-gradient(90deg, #2563eb, #0ea5e9);
}

.vs-quality-dim p {
  margin: 0;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.55;
}

.vs-quality-dim small {
  display: block;
  margin-top: 2px;
  color: var(--muted);
  font-size: 10px;
  line-height: 1.5;
}

.vs-quality-issues {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--card);
}

.vs-quality-issues > strong,
.vs-quality-strengths > strong,
.vs-quality-benchmark > strong {
  font-size: 12px;
}

.vs-quality-issues ul {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
}

.vs-quality-issues li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--muted) 6%, var(--app-bg));
}

.vs-quality-issues li.error {
  background: color-mix(in srgb, #dc2626 7%, var(--app-bg));
}

.vs-quality-issues li.warn {
  background: color-mix(in srgb, #f59e0b 8%, var(--app-bg));
}

.vs-quality-issue-tag {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--card);
  border: 1px solid var(--border);
  color: var(--muted);
  font-size: 10px;
  line-height: 1.7;
}

.vs-quality-issues li.error .vs-quality-issue-tag {
  color: #b91c1c;
  border-color: color-mix(in srgb, #dc2626 35%, var(--border));
}

.vs-quality-issues li.warn .vs-quality-issue-tag {
  color: #b45309;
  border-color: color-mix(in srgb, #f59e0b 35%, var(--border));
}

.vs-quality-issues li p {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--text);
}

.vs-quality-issues li small {
  display: block;
  margin-top: 2px;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.55;
}

.vs-quality-strengths,
.vs-quality-benchmark {
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--border);
  background: color-mix(in srgb, var(--muted) 4%, var(--app-bg));
}

.vs-quality-strengths > div,
.vs-quality-benchmark > div {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  margin-top: 6px;
  color: var(--muted);
  font-size: 11px;
  line-height: 1.6;
}

.vs-quality-strengths span {
  color: #15803d;
}

@media (max-width: 900px) {
  .vs-script-grid,
  .vs-autoedit-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .vs-scene-script-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .vs-scene-script-grid :deep(.el-input:nth-child(5)) {
    grid-column: 1 / -1;
  }

  .vs-quality-dims {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 900px) {
  .vs-ai-auto-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .vs-ai-mode-tabs,
  .vs-ai-auto-grid,
  .vs-script-grid,
  .vs-autoedit-grid,
  .vs-scene-script-grid,
  .vs-autoedit-assets :deep(.el-checkbox-group) {
    grid-template-columns: minmax(0, 1fr);
  }

  .vs-scene-script-grid :deep(.el-input:nth-child(5)) {
    grid-column: auto;
  }

  .vs-preflight-ai-row,
  .vs-quality-hero {
    flex-direction: column;
    align-items: flex-start;
  }

  .vs-quality-hero-score {
    flex-direction: row;
    gap: 8px;
    width: auto;
    padding: 6px 12px;
  }

  .vs-quality-hero-score strong {
    font-size: 28px;
  }

  .vs-edit-row {
    align-items: flex-start;
  }

  .vs-tool-header {
    flex-wrap: wrap;
    align-items: flex-start;
    gap: 8px;
  }

  .vs-tool-header-text strong {
    font-size: 15px;
  }

  .vs-tool-panel {
    padding: 14px;
    border-radius: 14px;
  }

  .vs-tool-footer {
    justify-content: stretch;
  }

  .vs-tool-footer :deep(.el-button) {
    flex: 1 1 auto;
  }
}

/* ================= 页面设计优化（视觉层级） ================= */

/* 头部操作区：主行动 / 工具组 / 次级操作 三层结构 */
.vs-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

/* 特色主按钮：渐变 + 光泽 + 悬浮提升，全页唯一强调 */
.vs-actions :deep(.vs-hero-btn.el-button--primary) {
  --el-button-bg-color: var(--brand);
  background:
    linear-gradient(135deg, var(--brand) 0%, color-mix(in srgb, var(--brand) 72%, #7c5cff) 100%);
  border: none;
  box-shadow:
    0 2px 10px color-mix(in srgb, var(--brand) 38%, transparent),
    inset 0 1px 0 rgb(255 255 255 / 18%);
  font-weight: 700;
  letter-spacing: 0.02em;
  position: relative;
  overflow: hidden;
  padding: 10px 18px;
  transition: transform 0.16s ease, box-shadow 0.16s ease, filter 0.16s ease;
}

.vs-actions :deep(.vs-hero-btn.el-button--primary:hover:not(:disabled)) {
  transform: translateY(-1px);
  box-shadow:
    0 5px 16px color-mix(in srgb, var(--brand) 46%, transparent),
    inset 0 1px 0 rgb(255 255 255 / 22%);
  filter: saturate(1.05);
}

.vs-actions :deep(.vs-hero-btn.el-button--primary::after) {
  content: '';
  position: absolute;
  inset: 0 auto 0 0;
  width: 34%;
  background: linear-gradient(100deg, transparent, rgb(255 255 255 / 14%), transparent);
  transform: translateX(-120%);
  transition: transform 0.5s ease;
  pointer-events: none;
}

.vs-actions :deep(.vs-hero-btn.el-button--primary:hover::after) {
  transform: translateX(320%);
}

/* 工具组：紧凑胶囊容器，视觉上与主行动分离 */
.vs-tool-group {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  background: color-mix(in srgb, var(--app-bg) 72%, transparent);
}

.vs-tool-group :deep(.el-button + .el-button) {
  margin-left: 0;
}

.vs-tool-group :deep(.el-button) {
  border: none;
  background: transparent;
  color: var(--muted);
}

.vs-tool-group :deep(.el-button:hover:not(:disabled)) {
  background: color-mix(in srgb, var(--brand) 10%, transparent);
  color: var(--text);
}

.vs-actions-divider {
  width: 1px;
  height: 22px;
  background: var(--border-muted);
  margin: 0 2px;
}

/* 状态条：胶囊组替代长句（容器中性化，原品牌底为长文案设计） */
.vs-status-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  background: var(--panel);
  color: var(--muted);
}

.vs-status-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
  border: 1px solid var(--border-muted);
  border-radius: 999px;
  padding: 3px 11px;
  background: color-mix(in srgb, var(--app-bg) 80%, transparent);
  cursor: help;
}

.vs-status-chip .vs-status-dot {
  position: static;
  margin: 0;
}

.vs-status-chip.ok .vs-status-dot { background: var(--success); }
.vs-status-chip.bad { color: var(--danger); border-color: color-mix(in srgb, var(--danger) 40%, transparent); }
.vs-status-chip.bad .vs-status-dot { background: var(--danger); }
.vs-status-chip.warn { color: var(--warning); border-color: color-mix(in srgb, var(--warning) 40%, transparent); }
.vs-status-chip.warn .vs-status-dot { background: var(--warning); }

/* 面板身份强调条：模板库 / 编辑器 / 预览 / 预检 / 渲染 五个区域各有颜色 */
.vs-template-panel > .vs-panel-head strong,
.vs-editor-panel > .vs-panel-head strong,
.vs-preview-panel > .vs-panel-head strong,
.vs-preflight-panel > .vs-panel-head strong,
.vs-render-panel > .vs-panel-head strong {
  position: relative;
  padding-left: 10px;
}

.vs-template-panel > .vs-panel-head strong::before,
.vs-editor-panel > .vs-panel-head strong::before,
.vs-preview-panel > .vs-panel-head strong::before,
.vs-preflight-panel > .vs-panel-head strong::before,
.vs-render-panel > .vs-panel-head strong::before {
  content: '';
  position: absolute;
  left: 0;
  top: 50%;
  transform: translateY(-50%);
  width: 3px;
  height: 14px;
  border-radius: 2px;
}

.vs-template-panel > .vs-panel-head strong::before { background: var(--brand); }
.vs-editor-panel > .vs-panel-head strong::before { background: var(--muted); }
.vs-preview-panel > .vs-panel-head strong::before { background: #a371f7; }
.vs-preflight-panel > .vs-panel-head strong::before { background: var(--success); }
.vs-render-panel > .vs-panel-head strong::before { background: var(--warning); }

/* 镜头列表头：长滚动时吸附顶部，毛玻璃底 */
.vs-scenes-head {
  position: sticky;
  top: -14px;
  z-index: 5;
  backdrop-filter: blur(10px);
  background: color-mix(in srgb, var(--panel) 82%, transparent);
  border-radius: 10px;
  padding: 8px 10px;
}

/* 场景卡选中态：左侧品牌色 accent 条 + 边框呼应 */
.vs-scene-card {
  position: relative;
}

.vs-scene-card::before {
  content: '';
  position: absolute;
  left: -1px;
  top: 10px;
  bottom: 10px;
  width: 3px;
  border-radius: 0 3px 3px 0;
  background: transparent;
  transition: background 0.18s ease;
}

.vs-scene-card.active::before {
  background: var(--brand);
}

/* 面板内滚动区：细滚动条 */
.vs-template-panel ::-webkit-scrollbar,
.vs-editor-panel ::-webkit-scrollbar,
.vs-side-col ::-webkit-scrollbar {
  width: 6px;
  height: 6px;
}

.vs-template-panel ::-webkit-scrollbar-thumb,
.vs-editor-panel ::-webkit-scrollbar-thumb,
.vs-side-col ::-webkit-scrollbar-thumb {
  background: color-mix(in srgb, var(--muted) 35%, transparent);
  border-radius: 3px;
}

.vs-template-panel ::-webkit-scrollbar-track,
.vs-editor-panel ::-webkit-scrollbar-track,
.vs-side-col ::-webkit-scrollbar-track {
  background: transparent;
}

/* 弱动效下关闭主按钮光泽扫过 */
@media (prefers-reduced-motion: reduce) {
  .vs-actions :deep(.vs-hero-btn.el-button--primary::after) {
    display: none;
  }
}

/* ================= 页面设计与动画优化 ================= */

/* 三栏面板入场：依次轻微上浮淡入（仅首次挂载） */
.vs-layout > * {
  animation: vs-panel-in 0.42s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.vs-layout > *:nth-child(2) {
  animation-delay: 70ms;
}

.vs-layout > *:nth-child(3) {
  animation-delay: 140ms;
}

@keyframes vs-panel-in {
  from {
    opacity: 0;
    transform: translateY(14px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/* 镜头卡片：拖拽/增删时的 FLIP 重排与进出场 */
.vs-scene-move,
.vs-scene-enter-active,
.vs-scene-leave-active {
  transition:
    transform 0.3s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.24s ease;
}

.vs-scene-enter-from {
  opacity: 0;
  transform: translateY(10px) scale(0.985);
}

.vs-scene-leave-to {
  opacity: 0;
  transform: scale(0.96);
}

.vs-scene-leave-active {
  position: absolute;
  width: 100%;
  pointer-events: none;
}

.vs-scene-list {
  position: relative;
}

/* 拖拽悬浮态：把手抓起时卡片微抬 */
.vs-scene-card {
  transition:
    border-color 0.16s ease,
    box-shadow 0.16s ease,
    transform 0.16s ease;
}

.vs-scene-card:hover {
  transform: translateY(-1px);
}

/* 手机预览：切换镜头时标题先入、字幕稍后跟入 */
.vs-phone-swap {
  animation: vs-phone-in 0.34s cubic-bezier(0.22, 1, 0.36, 1) both;
}

.vs-phone-swap-delayed {
  animation: vs-phone-in 0.34s cubic-bezier(0.22, 1, 0.36, 1) 70ms both;
}

@keyframes vs-phone-in {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/* 预览圆点：当前镜呼吸提示 */
.vs-dot.active {
  animation: vs-dot-pulse 2.2s ease-in-out infinite;
}

@keyframes vs-dot-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--brand, #4493f8) 45%, transparent);
  }
  50% {
    box-shadow: 0 0 0 4px transparent;
  }
}

/* 状态条指示点：可用时缓慢呼吸 */
.vs-status-dot.ok {
  animation: vs-status-breathe 2.6s ease-in-out infinite;
}

@keyframes vs-status-breathe {
  0%,
  100% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--success, #2da44e) 40%, transparent);
  }
  50% {
    box-shadow: 0 0 0 5px transparent;
  }
}

/* 按钮按压反馈（工坊内所有主按钮） */
.video-studio-view .el-button:not(:disabled):active {
  transform: scale(0.968);
  transition: transform 0.08s ease;
}

/* 模板库加载骨架：微光扫过 */
.vs-template-skeleton {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 4px 0;
}

.vs-skeleton-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.vs-skeleton-line {
  height: 12px;
  border-radius: 6px;
  background: linear-gradient(
    100deg,
    color-mix(in srgb, var(--muted, #8b949e) 12%, transparent) 40%,
    color-mix(in srgb, var(--muted, #8b949e) 26%, transparent) 50%,
    color-mix(in srgb, var(--muted, #8b949e) 12%, transparent) 60%
  );
  background-size: 200% 100%;
  animation: vs-skeleton-sweep 1.3s ease-in-out infinite;
}

.vs-skeleton-line.w-60 { width: 60%; }
.vs-skeleton-line.w-90 { width: 90%; }
.vs-skeleton-line.w-40 { width: 40%; }

@keyframes vs-skeleton-sweep {
  from { background-position: 120% 0; }
  to { background-position: -80% 0; }
}

/* 质量分小条：宽度变化平滑过渡 */
.vs-quality-mini-bars b {
  transition: width 0.5s cubic-bezier(0.22, 1, 0.36, 1);
}

/* 弱动效偏好：关闭装饰性动画，保留状态切换 */
@media (prefers-reduced-motion: reduce) {
  .vs-layout > *,
  .vs-phone-swap,
  .vs-phone-swap-delayed,
  .vs-dot.active,
  .vs-status-dot.ok,
  .vs-skeleton-line {
    animation: none;
  }

  .vs-scene-move,
  .vs-scene-enter-active,
  .vs-scene-leave-active {
    transition: none;
  }

  .video-studio-view .el-button:not(:disabled):active {
    transform: none;
  }
}
</style>