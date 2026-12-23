import { http } from './http'

export interface VideoRenderAspect {
  value: string
  width: number
  height: number
  tag: string
}

export interface VideoTtsVoice {
  id?: string
  name: string
  label?: string
  culture: string
  gender: string
  style?: string
  desc?: string
  base_voice?: string
  base_label?: string
  group_label?: string
  variant?: string
  pitch?: number
  tempo?: number
}

export interface VideoTtsStatus {
  available: boolean
  provider: string
  provider_label: string
  voices: VideoTtsVoice[]
  default_voice: string
  model: string
  error: string
}

export interface VideoPlatform {
  id: string
  label: string
  aspect: string
  width: number
  height: number
  min_duration: number
  max_duration: number
  max_size_mb: number
  fps_min: number
  require_audio: boolean
  safe_area: { top: number; bottom: number; right: number }
  notes: string
}

export interface VideoRenderStatus {
  ready: boolean
  ffmpeg: { available: boolean; path: string; version: string; error: string }
  font: { available: boolean; regular: string; bold: string }
  tts: VideoTtsStatus
  aspects: VideoRenderAspect[]
  platforms: VideoPlatform[]
  storyboard_count: number
  storyboard_tones?: string[]
  limits: {
    width_range: [number, number]
    height_range: [number, number]
    fps_range: [number, number]
    scene_duration_range: [number, number]
    max_scenes: number
    max_total_duration: number
    max_batch_items: number
  }
}

export interface VideoTemplate {
  name: string
  file: string
  path: string
  scene_count: number
  duration: number
  width: number
  height: number
  fps: number
  has_bgm: boolean
  has_voiceover: boolean
  placeholders: string[]
  updated_at: number
}

export interface VideoTemplateDetail {
  name: string
  storyboard: Record<string, unknown>
  asset_dir: string
  placeholders: string[]
}

export interface VideoPreflightCheck {
  key: string
  name: string
  ok: boolean
  detail: string
  level: 'error' | 'warn' | 'info' | string
}

export interface VideoComplianceHit {
  scene: number | null
  field: string
  field_label: string
  word: string
  category: string
  advice: string
}

export interface VideoSafeAreaOverlap {
  scene: number
  field: string
  field_label: string
  zone: string
  box: number[]
}

export interface VideoQualityDimension {
  key: string
  label: string
  weight: number
  score: number
  detail: string
  evidence?: string[]
}

export interface VideoQualityIssue {
  dimension: string
  severity: 'error' | 'warn' | 'info' | string
  text: string
  advice: string
  scene?: number | null
}

export interface VideoQualityResult {
  ok: boolean
  mode?: 'storyboard' | 'rendered' | string
  score: number
  grade: string
  grade_label: string
  summary: string
  dimensions: VideoQualityDimension[]
  issues: VideoQualityIssue[]
  strengths: string[]
  top_actions: string[]
  metrics: Record<string, number>
  benchmark: Record<string, string>
  job_id?: string
  file?: string
  actual?: {
    score: number
    grade: string
    dimensions: VideoQualityDimension[]
    issues: Array<{ level: string; text: string }>
    suggestions: string[]
    probe?: Record<string, unknown>
    audio?: Record<string, unknown>
    shots?: Record<string, unknown>
  }
  storyboard_quality?: VideoQualityResult | null
  preflight?: Record<string, unknown>
}

export interface VideoPreflightResult {
  ok: boolean
  publishable: boolean
  verdict: string
  score: number
  platform: VideoPlatform
  errors: string[]
  warnings: string[]
  checks: VideoPreflightCheck[]
  compliance: { hits: VideoComplianceHit[]; total: number }
  safe_area: {
    ratio: { top: number; bottom: number; right: number }
    overlaps: VideoSafeAreaOverlap[]
  }
  suggestions: string[]
  quality?: VideoQualityResult
  storyboard: Record<string, unknown> | null
}

export interface VideoRenderCheck {
  name: string
  ok: boolean
  detail: string
  level: string
}

export interface VideoRenderJobItem {
  name: string
  file: string
  ok: boolean
  rendered: boolean
  error: string
  download_url: string
  aspect?: string
  schema_warnings?: string[]
  render?: {
    width: number
    height: number
    fps: number
    target_duration: number
    scenes: number
    size_bytes: number
    voiceover_count?: number
    elapsed_sec: number
    expect_audio_signal?: boolean
  } | null
  validation?: {
    ok: boolean
    errors: string[]
    warnings: string[]
    checks: VideoRenderCheck[]
  } | null
  storyboard?: Record<string, unknown> | null
}

export interface VideoRenderJobResult {
  ok: boolean
  job_id: string
  created_at: string
  output_dir: string
  summary: { total: number; ok: number; failed: number; elapsed_sec?: number }
  items: VideoRenderJobItem[]
}

export interface VideoSaveResult {
  ok: boolean
  name: string
  path: string
  placeholders: string[]
  storyboard: Record<string, unknown>
}

export async function getVideoRenderStatus(): Promise<VideoRenderStatus> {
  const { data } = await http.get<VideoRenderStatus>('/video-render/status')
  return data
}

export async function getVideoRenderPlatforms(): Promise<{
  platforms: VideoPlatform[]
  aspects: VideoRenderAspect[]
}> {
  const { data } = await http.get<{ platforms: VideoPlatform[]; aspects: VideoRenderAspect[] }>(
    '/video-render/platforms',
  )
  return data
}

export async function listVideoTemplates(): Promise<{ items: VideoTemplate[] }> {
  const { data } = await http.get<{ items: VideoTemplate[] }>('/video-render/templates')
  return { items: Array.isArray(data.items) ? data.items : [] }
}

export async function getVideoTemplate(name: string): Promise<VideoTemplateDetail> {
  const { data } = await http.get<VideoTemplateDetail>(
    `/video-render/templates/${encodeURIComponent(name)}`,
  )
  return data
}

export async function validateVideoStoryboard(
  storyboard: Record<string, unknown>,
  assetDir = '',
): Promise<{ ok: boolean; errors: string[]; warnings: string[] }> {
  const { data } = await http.post<{ ok: boolean; errors: string[]; warnings: string[] }>(
    '/video-render/storyboards/validate',
    { storyboard, asset_dir: assetDir },
  )
  return data
}

export async function saveVideoStoryboard(
  storyboard: Record<string, unknown>,
  name = '',
): Promise<VideoSaveResult> {
  const { data } = await http.post<VideoSaveResult>('/video-render/storyboards/save', {
    storyboard,
    name,
  })
  return data
}

export async function preflightVideoStoryboard(payload: {
  storyboard?: Record<string, unknown>
  template?: string
  asset_dir?: string
  platform: string
}): Promise<VideoPreflightResult> {
  const { data } = await http.post<VideoPreflightResult>('/video-render/preflight', payload, {
    timeout: 60_000,
  })
  return data
}

export async function renderVideoStoryboard(
  storyboard: Record<string, unknown>,
  aspects: string[] = [],
  assetDir = '',
): Promise<VideoRenderJobResult> {
  const { data } = await http.post<VideoRenderJobResult>(
    '/video-render/render',
    { storyboard, asset_dir: assetDir, aspects },
    { timeout: 300_000 },
  )
  return data
}

export async function renderVideoMatrix(payload: {
  storyboard?: Record<string, unknown>
  template?: string
  variables: Array<Record<string, unknown>>
  aspects?: string[]
  asset_dir?: string
}): Promise<VideoRenderJobResult> {
  const { data } = await http.post<VideoRenderJobResult>('/video-render/render-matrix', payload, {
    timeout: 600_000,
  })
  return data
}

export interface VideoJobStoryboard {
  job_id: string
  file: string
  name: string
  aspect: string
  from_sidecar: boolean
  storyboard: Record<string, unknown>
}

export interface VideoInsightRecord extends VideoPerformanceItem {
  rank: number
  aspect: string
  template: string
  platform_label: string
}

export interface VideoInsightGroup {
  key: string
  label: string
  count: number
  metrics: VideoPerformanceMetrics
  names?: string[]
}

export interface VideoInsightSuggestion {
  level: 'good' | 'warn' | 'danger' | 'info' | string
  title: string
  detail: string
}

export interface VideoPerformanceInsights {
  generated_at: string
  summary: VideoPerformanceMetrics & { count: number }
  ranking: VideoInsightRecord[]
  top: VideoInsightRecord[]
  bottom: VideoInsightRecord[]
  platforms: VideoInsightGroup[]
  aspects: VideoInsightGroup[]
  suggestions: VideoInsightSuggestion[]
}

/** 带鉴权下载成片 / 交付包（Cookie / X-Auth-Token 均支持） */
export async function fetchVideoRenderBlob(path: string): Promise<Blob> {
  const { data } = await http.get<Blob>(path, { responseType: 'blob', timeout: 180_000 })
  return data
}

export async function fetchVideoRenderPackage(jobId: string): Promise<Blob> {
  const { data } = await http.get<Blob>(
    `/video-render/jobs/${encodeURIComponent(jobId)}/package`,
    { responseType: 'blob', timeout: 300_000 },
  )
  return data
}

export async function getVideoJobStoryboard(
  jobId: string,
  file = '',
): Promise<VideoJobStoryboard> {
  const { data } = await http.get<VideoJobStoryboard>(
    `/video-render/jobs/${encodeURIComponent(jobId)}/storyboard`,
    { params: file ? { file } : undefined },
  )
  return data
}

export async function getVideoPerformanceInsights(): Promise<VideoPerformanceInsights> {
  const { data } = await http.get<VideoPerformanceInsights>(
    '/video-render/performance/insights',
    { timeout: 60_000 },
  )
  return data
}

/* ---------------- 历史任务 / 审片分享 / 版本对比 / 投放回流 ---------------- */

export interface VideoRenderJobSummaryItem {
  name: string
  file: string
  ok: boolean
  error: string
}

export interface VideoRenderJobSummary {
  job_id: string
  created_at: string
  summary: { total: number; ok: number; failed: number; elapsed_sec?: number }
  items: VideoRenderJobSummaryItem[]
}

export type VideoReviewDecision = 'approve' | 'reject' | 'comment' | string

export interface VideoReviewFeedback {
  id: string
  reviewer: string
  decision: VideoReviewDecision
  decision_label: string
  comment: string
  created_at: string
}

export interface VideoReviewShare {
  token: string
  job_id: string
  title: string
  note: string
  owner_name: string
  created_at: string
  expires_at: string
  revoked: boolean
  revoked_at: string
  expired: boolean
  views: number
  protected: boolean
  path: string
  feedback_count: number
  latest_feedback: VideoReviewFeedback | null
  last_viewed_at: string
  access_log: Array<{ at: string; ip: string; ua: string }>
  feedback?: VideoReviewFeedback[]
}

export interface VideoReviewPublicScene {
  duration: number
  background: string
  title: string
  subtitle: string
  voiceover: string
  voice: string
  transition: string
  has_audio: boolean
}

export interface VideoReviewPublicItem {
  name: string
  file: string
  ok: boolean
  error: string
  aspect: string
  render: {
    width?: number
    height?: number
    fps?: number
    target_duration?: number
    scenes?: number
    size_bytes?: number
    voiceover_count?: number
  }
  validation: {
    ok: boolean
    errors: string[]
    checks: VideoRenderCheck[]
  }
  storyboard: {
    name: string
    width?: number
    height?: number
    fps?: number
    total_duration?: number
    has_bgm: boolean
    has_voiceover: boolean
    scenes: VideoReviewPublicScene[]
  }
  compliance_hits: VideoComplianceHit[]
}

export interface VideoReviewPublicData {
  title: string
  note: string
  owner_name: string
  created_at: string
  expires_at: string
  views: number
  protected: boolean
  job: {
    job_id: string
    created_at: string
    summary: Record<string, number>
    items: VideoReviewPublicItem[]
  }
  feedback: VideoReviewFeedback[]
}

export interface VideoPerformanceMetrics {
  impressions: number
  clicks: number
  conversions: number
  spend: number
  revenue: number
  ctr: number
  cvr: number
  cpc: number
  cpa: number | null
  roi: number
  cpm: number
}

export interface VideoPerformanceItem {
  id: string
  job_id: string
  file: string
  name: string
  platform: string
  date_start: string
  date_end: string
  note: string
  updated_by: string
  created_at: string
  updated_at: string
  metrics: VideoPerformanceMetrics
}

export interface VideoPerformanceList {
  items: VideoPerformanceItem[]
  summary: VideoPerformanceMetrics & { count: number }
}

export interface VideoPerformancePayload {
  job_id: string
  file?: string
  platform?: string
  date_start?: string
  date_end?: string
  note?: string
  impressions: number
  clicks: number
  conversions: number
  spend: number
  revenue: number
}

export interface VideoCompareChange {
  scope: 'render' | 'storyboard' | 'scene' | 'item' | string
  scene?: number
  field: string
  label: string
  before: unknown
  after: unknown
}

export interface VideoCompareItem {
  index: number
  key: string
  name: string
  base_file: string
  target_file: string
  base_item: Record<string, unknown> | null
  target_item: Record<string, unknown> | null
  changes: VideoCompareChange[]
  scene_changes: VideoCompareChange[]
  performance: {
    base: VideoPerformanceItem | null
    target: VideoPerformanceItem | null
    delta: Record<string, number>
  } | null
}

export interface VideoCompareJobPayload {
  job_id: string
  created_at: string
  summary: Record<string, number>
  items: Array<Record<string, unknown>>
}

export interface VideoCompareResult {
  same: boolean
  base: VideoCompareJobPayload
  target: VideoCompareJobPayload
  items: VideoCompareItem[]
  summary: {
    base_job_id: string
    target_job_id: string
    change_count: number
    scene_change_count: number
    item_count: number
  }
}

export async function listVideoRenderJobs(limit = 30): Promise<{ items: VideoRenderJobSummary[] }> {
  const { data } = await http.get<{ items: VideoRenderJobSummary[] }>('/video-render/jobs', {
    params: { limit },
  })
  return { items: Array.isArray(data.items) ? data.items : [] }
}

export async function getVideoRenderJob(jobId: string): Promise<VideoRenderJobResult> {
  const { data } = await http.get<VideoRenderJobResult>(
    `/video-render/jobs/${encodeURIComponent(jobId)}`,
  )
  return data
}

export async function createVideoReviewShare(
  jobId: string,
  payload: { title?: string; note?: string; expires_days?: number; password?: string } = {},
): Promise<{ share: VideoReviewShare }> {
  const { data } = await http.post<{ share: VideoReviewShare }>(
    `/video-render/jobs/${encodeURIComponent(jobId)}/review-share`,
    payload,
  )
  return data
}

export async function listVideoReviewShares(jobId = ''): Promise<{ items: VideoReviewShare[] }> {
  const { data } = await http.get<{ items: VideoReviewShare[] }>('/video-render/reviews', {
    params: jobId ? { job_id: jobId } : undefined,
  })
  return { items: Array.isArray(data.items) ? data.items : [] }
}

export async function revokeVideoReviewShare(token: string): Promise<{ ok: boolean }> {
  const { data } = await http.delete<{ ok: boolean }>(
    `/video-render/reviews/${encodeURIComponent(token)}`,
  )
  return data
}

export async function compareVideoRenderJobs(
  baseJobId: string,
  targetJobId: string,
): Promise<VideoCompareResult> {
  const { data } = await http.get<VideoCompareResult>(
    `/video-render/jobs/${encodeURIComponent(baseJobId)}/compare/${encodeURIComponent(targetJobId)}`,
    { timeout: 60_000 },
  )
  return data
}

export async function listVideoPerformance(jobId = ''): Promise<VideoPerformanceList> {
  const { data } = await http.get<VideoPerformanceList>('/video-render/performance', {
    params: jobId ? { job_id: jobId } : undefined,
  })
  return {
    items: Array.isArray(data.items) ? data.items : [],
    summary: data.summary || {
      impressions: 0,
      clicks: 0,
      conversions: 0,
      spend: 0,
      revenue: 0,
      ctr: 0,
      cvr: 0,
      cpc: 0,
      cpa: null,
      roi: 0,
      cpm: 0,
      count: 0,
    },
  }
}

export async function saveVideoPerformance(
  payload: VideoPerformancePayload,
): Promise<{ ok: boolean; item: VideoPerformanceItem }> {
  const { data } = await http.post<{ ok: boolean; item: VideoPerformanceItem }>(
    '/video-render/performance',
    payload,
  )
  return data
}

export async function deleteVideoPerformance(recordId: string): Promise<{ ok: boolean }> {
  const { data } = await http.delete<{ ok: boolean }>(
    `/video-render/performance/${encodeURIComponent(recordId)}`,
  )
  return data
}

/** 公开审片页数据（无需登录；401 表示需要访问密码） */
export async function getPublicVideoReview(
  token: string,
  password = '',
): Promise<VideoReviewPublicData> {
  const { data } = await http.get<VideoReviewPublicData>(
    `/review/${encodeURIComponent(token)}`,
    {
      headers: password ? { 'X-Review-Password': password } : undefined,
      skipAuthHeader: true,
      skipAuthExpired: true,
    },
  )
  return data
}

export async function submitPublicVideoReviewFeedback(
  token: string,
  payload: { reviewer: string; decision: string; comment: string },
  password = '',
): Promise<{ ok: boolean; feedback: VideoReviewFeedback[] }> {
  const { data } = await http.post<{ ok: boolean; feedback: VideoReviewFeedback[] }>(
    `/review/${encodeURIComponent(token)}/feedback`,
    payload,
    {
      headers: password ? { 'X-Review-Password': password } : undefined,
      skipAuthHeader: true,
      skipAuthExpired: true,
    },
  )
  return data
}

/** 公开审片成片播放地址（带密码时走查询参数，video 标签可直接使用） */
export function publicVideoReviewVideoUrl(token: string, filename: string, password = ''): string {
  const base = import.meta.env.VITE_API_BASE ?? '/api'
  const encodedToken = encodeURIComponent(token)
  const encodedFile = encodeURIComponent(filename)
  const query = password ? `?pwd=${encodeURIComponent(password)}` : ''
  return `${base}/review/${encodedToken}/videos/${encodedFile}${query}`
}

/* ---------------- 工坊素材库 / 品牌包 / AI 生成分镜 ---------------- */

export type VideoAssetKind = 'image' | 'video' | 'audio'

export interface VideoAsset {
  name: string
  kind: VideoAssetKind | string
  ext: string
  size_bytes: number
  modified_at: string
  url: string
  limit_bytes: number
}

export interface VideoAssetList {
  items: VideoAsset[]
  counts: { all: number; image: number; video: number; audio: number }
  limits: Record<string, { bytes: number; label: string }>
}

export async function listVideoAssets(
  kind: 'all' | VideoAssetKind = 'all',
  keyword = '',
): Promise<VideoAssetList> {
  const { data } = await http.get<VideoAssetList>('/video-render/assets', {
    params: { kind, keyword },
  })
  return data
}

export async function uploadVideoAsset(file: File): Promise<VideoAsset> {
  const form = new FormData()
  form.append('file', file, file.name)
  const { data } = await http.post<{ item: VideoAsset }>('/video-render/assets', form, {
    timeout: 300_000,
  })
  return data.item
}

export async function deleteVideoAsset(name: string): Promise<{ ok: boolean; name: string }> {
  const { data } = await http.delete<{ ok: boolean; name: string }>(
    `/video-render/assets/${encodeURIComponent(name)}`,
  )
  return data
}

export interface VideoBrandOutro {
  title: string
  subtitle: string
  voiceover: string
  duration: number
}

export interface VideoBrandConfig {
  logo: string
  logo_position: 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right' | string
  logo_scale: number
  logo_opacity: number
  watermark_text: string
  watermark_opacity: number
  brand_color: string
  disclaimer: string
  outro: VideoBrandOutro
}

export interface VideoBrandPreset extends VideoBrandConfig {
  id: string
  name: string
  created_at?: string
  updated_at?: string
}

export async function listVideoBrands(): Promise<{ items: VideoBrandPreset[]; count: number }> {
  const { data } = await http.get<{ items: VideoBrandPreset[]; count: number }>(
    '/video-render/brands',
  )
  return data
}

export async function saveVideoBrand(
  payload: Partial<VideoBrandPreset> & { name: string },
): Promise<{ item: VideoBrandPreset; items: VideoBrandPreset[] }> {
  const { data } = await http.post<{ item: VideoBrandPreset; items: VideoBrandPreset[] }>(
    '/video-render/brands',
    payload,
  )
  return data
}

export async function deleteVideoBrand(
  brandId: string,
): Promise<{ ok: boolean; items: VideoBrandPreset[] }> {
  const { data } = await http.delete<{ ok: boolean; items: VideoBrandPreset[] }>(
    `/video-render/brands/${encodeURIComponent(brandId)}`,
  )
  return data
}

export interface VideoStoryboardGeneratePayload {
  product: string
  selling_points: string | string[]
  audience?: string
  brand_name?: string
  platform?: string
  aspect?: string
  duration?: number
  scene_count?: number
  tone?: string
  offer?: string
  cta?: string
  extra?: string
}

export interface VideoStoryboardGenerateResult {
  ok: boolean
  storyboard: Record<string, unknown>
  scene_count: number
  total_duration: number
  aspect: string
  platform: { id: string; label: string }
  tone: string
  compliance: { hits: VideoComplianceHit[]; total: number }
  suggestions: string[]
  model: string
  usage: Record<string, number>
}

export async function generateVideoStoryboard(
  payload: VideoStoryboardGeneratePayload,
): Promise<VideoStoryboardGenerateResult> {
  const { data } = await http.post<VideoStoryboardGenerateResult>(
    '/video-render/storyboard/generate',
    payload,
    { timeout: 180_000 },
  )
  return data
}

/* ---------------- AI 自动化：一键成片 / 分镜优化 / 合规修复 ---------------- */

export interface VideoAutoProduceStep {
  key: string
  name: string
  status: 'done' | 'skipped' | 'failed' | string
  detail: string
}

export interface VideoAutoProducePayload {
  prompt?: string
  product?: string
  selling_points?: string | string[]
  audience?: string
  brand_name?: string
  platform?: string
  aspect?: string
  duration?: number | null
  scene_count?: number | null
  tone?: string
  offer?: string
  cta?: string
  extra?: string
  brand_id?: string
  use_brand?: boolean
  voice?: string
  polish?: boolean
  auto_render?: boolean
}

export interface VideoAutoProduceResult {
  ok: boolean
  brief: Record<string, unknown> & { product?: string; scene_count?: number; duration?: number; tone?: string }
  storyboard: Record<string, unknown>
  steps: VideoAutoProduceStep[]
  automation: {
    brand: { id?: string; name?: string } | null
    voice: { id?: string; label?: string; reason?: string } | null
    bgm: { name?: string } | null
    polished: boolean
    fixed: string[]
  }
  preflight: VideoPreflightResult
  job: VideoRenderJobResult | null
  suggestions: string[]
  error: string
  model: string
  usage: Record<string, number>
}

export async function autoProduceVideo(
  payload: VideoAutoProducePayload,
): Promise<VideoAutoProduceResult> {
  const { data } = await http.post<VideoAutoProduceResult>(
    '/video-render/auto-produce',
    payload,
    { timeout: 600_000 },
  )
  return data
}

export interface VideoStoryboardOptimizePayload {
  storyboard: Record<string, unknown>
  instruction?: string
  mode?: 'optimize' | 'fix'
}

export interface VideoStoryboardOptimizeResult {
  ok: boolean
  storyboard: Record<string, unknown>
  summary: string
  changes: string[]
  mode: string
  compliance_before: number
  compliance_after: number
  compliance: { hits: VideoComplianceHit[]; total: number }
  model: string
  usage: Record<string, number>
}

export async function optimizeVideoStoryboard(
  payload: VideoStoryboardOptimizePayload,
): Promise<VideoStoryboardOptimizeResult> {
  const { data } = await http.post<VideoStoryboardOptimizeResult>(
    '/video-render/storyboard/optimize',
    payload,
    { timeout: 180_000 },
  )
  return data
}

export interface VideoAutoEditPayload {
  storyboard: Record<string, unknown>
  materials?: string[]
  platform?: string
  transition?: 'none' | 'fade'
  source_volume?: number | null
  brand_id?: string
  voice?: string
  bgm?: string
  bgm_keyword?: string
  tone?: string
  auto_render?: boolean
}

export interface VideoAutoEditPlanItem {
  scene: number
  duration: number
  material: string
  trim_start: number
  source_end: number
  speed: number
  effective_duration: number
  source_volume: number
  score: number
  reused: boolean
  notes: string[]
}

export interface VideoAutoEditResult {
  ok: boolean
  storyboard: Record<string, unknown>
  plan: VideoAutoEditPlanItem[]
  materials: Array<{
    name: string
    duration: number
    width: number
    height: number
    fps: number
    has_audio: boolean
    cuts: number[]
    window_count: number
    avg_score: number
  }>
  steps: VideoAutoProduceStep[]
  automation: {
    brand: { id?: string; name?: string } | null
    voice: { id?: string; label?: string; reason?: string } | null
    bgm: { name?: string } | null
  }
  preflight: VideoPreflightResult
  quality: VideoQualityResult | null
  job: VideoRenderJobResult | null
  suggestions: string[]
  error: string
}

export async function autoEditVideo(payload: VideoAutoEditPayload): Promise<VideoAutoEditResult> {
  const { data } = await http.post<VideoAutoEditResult>('/video-render/auto-edit', payload, {
    timeout: 600_000,
  })
  return data
}

export async function qualityCheckVideo(payload: {
  storyboard?: Record<string, unknown>
  template?: string
  asset_dir?: string
  platform?: string
  job_id?: string
  file?: string
}): Promise<VideoQualityResult> {
  const { data } = await http.post<VideoQualityResult>('/video-render/quality-check', payload, {
    timeout: 180_000,
  })
  return data
}

/* ---------- 投放数据联动：成片 ↔ 创意绑定 / 从投放数据拉取 / 粘贴报表解析 ---------- */

export interface PerformanceLink {
  ok: boolean
  job_id: string
  file: string
  material_id: string
  creative_id: number | null
  creative_title: string
}

export interface WindowMetrics {
  cost: number
  impression: number
  click: number
  leads: number
  conversion: number
  revenue: number
  cpl: number | null
  ctr: number | null
  cvr: number | null
  roi: number | null
  cpm: number | null
}

export interface PerformanceFetchResult {
  ok: boolean
  reason?: string
  date_start: string
  date_end: string
  metrics: WindowMetrics
}

export interface ParsedMetricsRow {
  ok: boolean
  rows: number
  metrics: {
    impressions: number
    clicks: number
    conversions: number
    spend: number
    revenue: number
  }
  date_start: string
  date_end: string
}

export async function getPerformanceLink(jobId: string, file: string): Promise<PerformanceLink> {
  const { data } = await http.get<PerformanceLink>('/video-render/performance/link', {
    params: { job_id: jobId, file },
  })
  return data
}

export async function bindPerformanceCreative(
  jobId: string,
  file: string,
  creativeId: number | null,
  title = '',
): Promise<PerformanceLink> {
  const { data } = await http.put<PerformanceLink>('/video-render/performance/link', {
    job_id: jobId,
    file,
    creative_id: creativeId,
    title,
  })
  return data
}

export async function fetchPerformanceData(
  creativeId: number,
  dateStart: string,
  dateEnd: string,
): Promise<PerformanceFetchResult> {
  const { data } = await http.post<PerformanceFetchResult>('/video-render/performance/fetch', {
    creative_id: creativeId,
    date_start: dateStart,
    date_end: dateEnd,
  })
  return data
}

export async function parsePerformanceRow(text: string): Promise<ParsedMetricsRow> {
  const { data } = await http.post<ParsedMetricsRow>('/video-render/performance/parse-row', { text })
  return data
}
