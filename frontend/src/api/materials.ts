import { http } from './http'

export interface MaterialDimension {
  key: string
  label: string
  weight: number
  score: number
  detail: string
}

export interface MaterialIssue {
  level: 'error' | 'warn' | 'info' | string
  text: string
}

export interface MaterialCheck {
  name: string
  ok: boolean
  detail: string
  level: string
}

export interface MaterialKeyframe {
  index: number
  t: number
  url: string
  brightness: number
  contrast: number
  saturation: number
  sharpness: number
}

export interface MaterialScene {
  index: number
  start: number
  end: number
  duration: number
  frame_url: string
}

export interface MaterialProbe {
  ok: boolean
  kind?: string
  duration: number
  width: number
  height: number
  fps: number
  video_codec?: string
  pix_fmt?: string
  audio_codec?: string
  has_audio?: boolean
  format?: string
  mode?: string
  error?: string
}

export interface MaterialUploadItem {
  code: string
  category: string
  category_label: string
  title: string
  detail: string
  advice: string
  fix_type: 'ai_fix' | 'ai_fix_rerender' | 'ai_review' | 'manual' | string
  scene?: number | null
  field?: string
  field_label?: string
  word?: string
  ai_issue_id?: string
  severity?: string
  fixed_in_draft?: boolean
}

export interface MaterialContentScan {
  checked: boolean
  source: string
  source_label: string
  hits: Array<Record<string, unknown>>
  total: number
  message: string
  ai_review: {
    reviewed: boolean
    reviewed_at: string
    risk_level: string
    risk_label: string
    compliance_score: number | null
    issue_count: number
    summary: string
    pending_rerender: boolean
  }
}

export interface MaterialPlatformUploadCheck {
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
  notes: string
  status: 'pass' | 'warn' | 'blocked' | string
  status_label: string
  can_upload: boolean
  summary: string
  blockers: MaterialUploadItem[]
  warnings: MaterialUploadItem[]
  content_scan: MaterialContentScan
}

export interface MaterialUploadCheck {
  platform: string
  status: 'pass' | 'warn' | 'blocked' | string
  status_label: string
  can_upload: boolean
  summary: string
  content_scan: MaterialContentScan
  platforms: MaterialPlatformUploadCheck[]
  evaluated_at: string
  note: string
}

export interface MaterialAIComplianceIssue {
  id: string
  category: string
  category_label: string
  severity: 'error' | 'warn' | 'info' | string
  title: string
  evidence: string
  advice: string
  word: string
  frame: number | null
  time: number | null
  fix_type: 'ai_fix' | 'manual' | string
  fixable: boolean
  fixed_in_draft?: boolean
}

export interface MaterialAICompliance {
  reviewed_at: string
  model: string
  risk_level: 'high' | 'medium' | 'low' | 'none' | string
  risk_label: string
  compliance_score: number
  summary: string
  issues: MaterialAIComplianceIssue[]
  strengths: string[]
  suggestions: string[]
  visible_text: string[]
  frame_count: number
  pending_rerender?: boolean
  fixed_at?: string
}

export interface MaterialAIReviewResult {
  ok: boolean
  ai_compliance: MaterialAICompliance
  upload_check: MaterialUploadCheck
  detail: MaterialDetailResult
  usage?: Record<string, number>
  model?: string
}

export interface MaterialAIFixResult {
  ok: boolean
  summary: string
  changes: string[]
  notes: string[]
  ai_called: boolean
  model: string
  usage?: Record<string, number>
  storyboard: Record<string, unknown>
  compliance_before: number
  compliance_after: number
  upload_check: MaterialUploadCheck
  detail: MaterialDetailResult
}

/** AI 内容质量评估：钩子/卖点/文案/视觉/节奏/CTA 六维（视觉模型按关键帧评估） */
export interface MaterialAIQuality {
  reviewed_at: string
  model: string
  summary: string
  content_score: number
  grade: string
  grade_label: string
  dimensions: Array<{ key: string; label: string; score: number; comment: string }>
  strengths: string[]
  improvements: Array<{ priority: 'high' | 'medium' | 'low' | string; title: string; detail: string }>
  frame_count: number
}

export interface MaterialQualityResult {
  ok: boolean
  ai_quality: MaterialAIQuality
  detail: MaterialDetailResult
  usage?: Record<string, number>
  model?: string
}

export interface MaterialAnalysis {
  source: string
  kind: 'video' | 'image' | string
  analyzed_at: string
  elapsed_sec: number
  score: number
  grade: string
  dimensions: MaterialDimension[]
  issues: MaterialIssue[]
  suggestions: string[]
  probe: MaterialProbe
  validation: {
    ok: boolean
    errors: string[]
    warnings: string[]
    checks: MaterialCheck[]
  }
  audio: {
    has_audio: boolean
    mean_db: number | null
    peak_db: number | null
    silent: boolean
  }
  visual: {
    keyframes: MaterialKeyframe[]
    average: Record<string, number>
  }
  shots: {
    count: number
    avg_duration: number
    cut_points: number[]
    error: string
    scenes: MaterialScene[]
  }
  storyboard_draft: Record<string, unknown> | null
  storyboard_errors: string[]
  storyboard_renderable: boolean
  has_thumbnail: boolean
  upload_check?: MaterialUploadCheck | null
  ai_compliance?: MaterialAICompliance | null
  ai_quality?: MaterialAIQuality | null
  render?: {
    job_id: string
    storyboard_name: string
    ok: boolean
    error: string
  }
}

export interface MaterialItem {
  id: string
  name: string
  source: 'render' | 'upload' | string
  kind: 'video' | 'image' | string
  ext: string
  size_bytes: number
  created_at: string
  width: number
  height: number
  duration: number
  fps: number
  analyzed: boolean
  score: number | null
  grade: string
  /** AI 内容质量分（未评估为 null） */
  content_score?: number | null
  content_grade?: string
  download_url: string
  thumbnail_url: string
  job_id: string
  storyboard_name: string
  /** 关联的投放创意（ad_creative.creative_id），未绑定为 null */
  creative_id?: number | null
  creative_title?: string
  readonly: boolean
  render_ok?: boolean
  upload_status?: string
  upload_label?: string
  upload_can_upload?: boolean | null
  upload_summary?: string
}

/* ---------- 素材投放效果 ---------- */

export interface CreativeOption {
  creative_id: number
  title: string
  video_type: string
  duration_sec: number
  recent_cost: number
  in_flight: boolean
}

export interface PerformanceMetrics {
  cost: number
  impression: number
  click: number
  leads: number
  conversion: number
  revenue: number
  cpl: number | null
  ctr: number | null
  cvr: number | null
  cpm: number | null
  roi: number | null
}

export interface CreativePerformance {
  ok: boolean
  days: number
  date_start: string
  date_end: string
  previous_period: string
  has_data: boolean
  current: PerformanceMetrics
  previous: PerformanceMetrics
  deltas: Record<string, number | null>
  anomalies: Array<Record<string, unknown>>
  trend: Array<{ date: string; cost: number; leads: number; cpl: number | null; roi: number | null }>
  creative: { creative_id: number; title: string; video_type: string; duration_sec: number }
}

export interface PerformanceOverviewItem {
  creative_id: number
  title: string
  creative_title: string
  video_type: string
  duration_sec?: number
  cost: number
  leads: number
  cpl: number | null
  ctr: number | null
  cvr: number | null
  roi: number | null
  material_id: string
  material_name: string
  score: number | null
  grade: string
  content_score?: number | null
  content_grade?: string
  /** 四象限横轴：内容分优先，未评估回退技术体检分 */
  quality_score?: number | null
  thumbnail_url: string
  linked: boolean
  /** 样本充足度提示（后端 ab_stats 口径）：非空表示比率排名不可靠 */
  sample_note?: string
}

export interface PerformanceQuadrant {
  label: string
  count: number
  items: PerformanceOverviewItem[]
}

export interface PerformanceOverview {
  ok: boolean
  days: number
  date_start: string
  date_end: string
  roi_floor: number
  score_floor: number
  min_cost_for_rank: number
  summary: {
    creatives_with_cost: number
    ranked: number
    /** 榜单中样本不足的条数：占比高时 TOP/BOTTOM 排名噪音大 */
    insufficient_sample: number
    linked: number
    linked_with_score: number
  }
  items: PerformanceOverviewItem[]
  top: PerformanceOverviewItem[]
  bottom: PerformanceOverviewItem[]
  quadrants: Record<string, PerformanceQuadrant>
}

/** 素材生命周期条目（起量期 vs 近 3 天对比） */
export interface LifecycleItem {
  creative_id: number
  title: string
  creative_title: string
  stage: 'new' | 'stable' | 'declining' | 'exhausted' | string
  stage_label: string
  active_days: number
  launch: { cost: number; leads: number; revenue: number; roi: number; cpl: number | null }
  recent: { cost: number; leads: number; revenue: number; roi: number; cpl: number | null }
  recent_cost: number
  roi_decay: number | null
  cpl_rise: number | null
  days_to_floor: number | null
  material_id: string
  material_name: string
  linked: boolean
  brief?: string
}

export interface LifecycleOverview {
  ok: boolean
  days: number
  anchor_date: string
  roi_floor: number
  decay_thresholds: { warn: number; critical: number }
  min_recent_cost: number
  summary: Record<string, number>
  items: LifecycleItem[]
  need_refresh: LifecycleItem[]
}

/** A/B 显著性判定结果 */
export interface AbVerdict {
  ok: boolean
  significant: boolean
  conclusion: string
  significance_level: number
  a: { title: string; cost: number; roi: number | null; cpl: number | null }
  b: { title: string; cost: number; roi: number | null; cpl: number | null }
  tests: Array<{
    key: string
    label: string
    testable: boolean
    z?: number | null
    p_value?: number | null
    significant?: boolean
    direction?: string
    better?: string
    required_per_arm?: number | null
    additional_cost_hint?: number | null
    note?: string
  }>
}

export interface WinningPatterns {
  ok: boolean
  days: number
  reason?: string
  brief: string
  tops: Array<{
    creative_id: number
    title: string
    roi: number | null
    cpl: number | null
    cost: number
    video_type: string
    linked: boolean
    /** 样本充足度提示（后端 ab_stats 口径） */
    sample_note?: string
  }>
  patterns: {
    top_count: number
    video_types: Record<string, number>
    creative_duration_median: number | null
    shot_count_mean: number | null
    shot_duration_mean: number | null
    brightness_mean: number | null
    material_duration_mean: number | null
    roi_median: number | null
    cpl_median: number | null
    /** 样本不足的 TOP 条数：占比高时共性提炼是噪音特征 */
    insufficient_sample_count?: number
  }
}

export interface MaterialSummary {
  total: number
  render: number
  upload: number
  video: number
  image: number
  analyzed: number
  avg_score: number | null
}

export interface MaterialLimits {
  max_video_bytes: number
  max_image_bytes: number
  max_video_duration_sec: number
  video_extensions: string[]
  image_extensions: string[]
}

export interface MaterialListResult {
  items: MaterialItem[]
  summary: MaterialSummary
  limits: MaterialLimits
}

export interface MaterialDetailResult {
  material: MaterialItem
  analysis: MaterialAnalysis | null
  warning?: string
}

export interface MaterialRenderItem {
  name: string
  file: string
  ok: boolean
  rendered: boolean
  error: string
  download_url: string
  validation?: { ok: boolean; errors: string[]; warnings: string[] } | null
}

export interface MaterialRenderResult {
  ok: boolean
  job_id: string
  created_at: string
  output_dir: string
  summary: { total: number; ok: number; failed: number }
  items: MaterialRenderItem[]
}

export interface MaterialStoryboardSaveResult {
  ok: boolean
  name: string
  path: string
  storyboard: Record<string, unknown>
}

export async function listMaterials(params?: {
  keyword?: string
  source?: 'all' | 'render' | 'upload'
  kind?: 'all' | 'video' | 'image'
  limit?: number
}): Promise<MaterialListResult> {
  const { data } = await http.get<MaterialListResult>('/materials', { params })
  return {
    items: Array.isArray(data.items) ? data.items : [],
    summary:
      data.summary || {
        total: 0,
        render: 0,
        upload: 0,
        video: 0,
        image: 0,
        analyzed: 0,
        avg_score: null,
      },
    limits:
      data.limits || {
        max_video_bytes: 200 * 1024 * 1024,
        max_image_bytes: 20 * 1024 * 1024,
        max_video_duration_sec: 180,
        video_extensions: ['.mp4', '.mov', '.webm', '.mkv', '.m4v'],
        image_extensions: ['.png', '.jpg', '.jpeg', '.webp', '.bmp'],
      },
  }
}

/** 上传视频/图片素材并自动分析（视频体积大时耗时较长，单独放宽超时） */
export async function uploadMaterial(file: File): Promise<MaterialDetailResult> {
  const form = new FormData()
  form.append('file', file, file.name)
  const { data } = await http.post<MaterialDetailResult>('/materials/upload', form, {
    timeout: 300_000,
  })
  return data
}

export async function getMaterial(materialId: string): Promise<MaterialDetailResult> {
  const { data } = await http.get<MaterialDetailResult>(`/materials/${encodeURIComponent(materialId)}`)
  return data
}

/** 执行素材分析（抽帧/音量/镜头切分/分镜还原），force=true 强制重算 */
export async function analyzeMaterial(
  materialId: string,
  force = false,
): Promise<MaterialDetailResult> {
  const { data } = await http.post<MaterialDetailResult>(
    `/materials/${encodeURIComponent(materialId)}/analyze`,
    undefined,
    { params: { force }, timeout: 180_000 },
  )
  return data
}

export async function deleteMaterial(
  materialId: string,
): Promise<{ ok: boolean; deleted: string; assets_kept?: string[] }> {
  const { data } = await http.delete<{ ok: boolean; deleted: string; assets_kept?: string[] }>(
    `/materials/${encodeURIComponent(materialId)}`,
  )
  return data
}

/** AI 内容质量评估：钩子/卖点/文案/视觉/节奏/CTA 六维打分与改进建议（会消耗模型额度） */
export async function runQualityReview(materialId: string): Promise<MaterialQualityResult> {
  const { data } = await http.post<MaterialQualityResult>(
    `/materials/${encodeURIComponent(materialId)}/ai-quality`,
    undefined,
    { timeout: 180_000 },
  )
  return data
}

/** AI 画面合规审查：抽检关键帧识别广告法/站外引流/违禁内容风险（会消耗模型额度） */
export async function aiReviewMaterial(
  materialId: string,
  payload?: { platform?: string },
): Promise<MaterialAIReviewResult> {
  const { data } = await http.post<MaterialAIReviewResult>(
    `/materials/${encodeURIComponent(materialId)}/ai-review`,
    { platform: payload?.platform || 'douyin' },
    { timeout: 180_000 },
  )
  return data
}

/** AI 自动修复：按平台修正画幅/帧率/时长并改写分镜合规文案（写回分镜草稿） */
export async function aiFixMaterial(
  materialId: string,
  payload?: { platform?: string; instruction?: string; issue_ids?: string[] },
): Promise<MaterialAIFixResult> {
  const { data } = await http.post<MaterialAIFixResult>(
    `/materials/${encodeURIComponent(materialId)}/ai-fix`,
    {
      platform: payload?.platform || 'douyin',
      instruction: payload?.instruction || '',
      issue_ids: payload?.issue_ids || [],
    },
    { timeout: 180_000 },
  )
  return data
}

/** 把分镜草稿（或编辑后的分镜）保存到 config/video_render/storyboards/ */
export async function saveMaterialStoryboard(
  materialId: string,
  payload: { name?: string; storyboard?: Record<string, unknown> },
): Promise<MaterialStoryboardSaveResult> {
  const { data } = await http.post<MaterialStoryboardSaveResult>(
    `/materials/${encodeURIComponent(materialId)}/storyboard/save`,
    payload,
  )
  return data
}

/** 用编辑后的分镜直接调用视频渲染（与「视频渲染」技能使用同一渲染链路） */
export async function renderMaterialStoryboard(
  storyboard: Record<string, unknown>,
): Promise<MaterialRenderResult> {
  const { data } = await http.post<MaterialRenderResult>(
    '/video-render/render',
    { storyboard, asset_dir: '' },
    { timeout: 300_000 },
  )
  return data
}

/** 通过带鉴权的请求读取素材文件/抽帧/成片（Cookie 或 X-Auth-Token 均受支持） */
export async function fetchMaterialBlob(path: string): Promise<Blob> {
  const { data } = await http.get<Blob>(path, {
    responseType: 'blob',
    timeout: 120_000,
  })
  return data
}

/* ---------- 素材投放效果 API ---------- */

/** 按标题检索投放创意（附带近 N 天消耗），供素材绑定选择 */
export async function searchCreatives(
  keyword: string,
  limit = 20,
): Promise<CreativeOption[]> {
  const { data } = await http.get<{ items: CreativeOption[] }>(
    '/materials/creatives/search',
    { params: { q: keyword, limit } },
  )
  return Array.isArray(data.items) ? data.items : []
}

/** 素材关联创意的投放效果（当前 vs 上一等长周期 + 异常 + 每日趋势） */
export async function getMaterialPerformance(
  materialId: string,
  days = 7,
): Promise<CreativePerformance> {
  const { data } = await http.get<CreativePerformance>(
    `/materials/${encodeURIComponent(materialId)}/performance`,
    { params: { days } },
  )
  return data
}

/** 绑定/解绑素材与投放创意（creative_id 为 null 表示解绑） */
export async function bindMaterialCreative(
  materialId: string,
  creativeId: number | null,
): Promise<{ ok: boolean; binding: Record<string, unknown> | null }> {
  const { data } = await http.put<{ ok: boolean; binding: Record<string, unknown> | null }>(
    `/materials/${encodeURIComponent(materialId)}/creative`,
    { creative_id: creativeId },
  )
  return data
}

/** 素材效果总览：在投创意效果榜 + 体检分 × ROI 四象限 */
export async function getPerformanceOverview(days = 7): Promise<PerformanceOverview> {
  const { data } = await http.get<PerformanceOverview>('/materials/performance/overview', {
    params: { days },
  })
  return data
}

/** 高效素材共性提炼（brief 可直接注入工坊 AI 生成分镜） */
export async function getWinningPatterns(days = 7): Promise<WinningPatterns> {
  const { data } = await http.get<WinningPatterns>(
    '/materials/performance/winning-patterns',
    { params: { days } },
  )
  return data
}

/** 素材生命周期总览：起量/稳定/衰退/待换新 + 换新队列（带换新需求 brief） */
export async function getLifecycleOverview(days = 7): Promise<LifecycleOverview> {
  const { data } = await http.get<LifecycleOverview>('/materials/lifecycle/overview', {
    params: { days },
  })
  return data
}

/** 两个创意的 A/B 显著性判定（CTR/CVR z 检验 + 最小样本量提示） */
export async function getAbVerdict(
  creativeA: number,
  creativeB: number,
): Promise<AbVerdict> {
  const { data } = await http.get<AbVerdict>('/materials/performance/ab', {
    params: { creative_a: creativeA, creative_b: creativeB },
  })
  return data
}

/** 登记换新替换关系（新创意接替衰退创意）：满 7 个投放日自动回访对比新旧并写通知 */
export async function replaceCreative(
  oldCreativeId: number,
  newCreativeId: number,
): Promise<{ ok: boolean; revisit_days: number; note: string }> {
  const { data } = await http.post<{ ok: boolean; revisit_days: number; note: string }>(
    '/materials/lifecycle/replace',
    { old_creative_id: oldCreativeId, new_creative_id: newCreativeId },
  )
  return data
}

/** 把高效素材共性沉淀为知识（覆盖更新）：对话里问「高效素材共性 / 按什么特征生成」直接引用 */
export async function saveWinningPatternsKnowledge(
  days = 7,
  topN = 8,
): Promise<{ ok: boolean; name?: string; note?: string; reason?: string }> {
  const { data } = await http.post<
    { ok: boolean; name?: string; note?: string; reason?: string }
  >('/materials/performance/winning-patterns/knowledge', {
    days,
    top_n: topN,
  })
  return data
}