#!/usr/bin/env node
/**
 * 前端设计一致性检查（无第三方依赖）。
 *
 * 目标：把「新代码不得引入硬编码颜色 / 非 scoped 样式 / 裸 button」变成可执行的闸门。
 * 采用「棘轮」策略：已有文件按基线计数，只允许下降不允许上升；新文件必须为 0。
 *
 * 用法：
 *   node scripts/design-lint.mjs            # 校验
 *   node scripts/design-lint.mjs --update   # 重新生成基线（需人工 review）
 */
import { readdirSync, readFileSync, statSync, writeFileSync, existsSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const SRC = join(ROOT, 'src')
const BASELINE_FILE = join(ROOT, 'design-baseline.json')
const UPDATE = process.argv.includes('--update')

/** 需要检查的目录（页面、组件、布局） */
const SCAN_DIRS = ['views', 'components', 'layouts']

function walk(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    const stat = statSync(full)
    if (stat.isDirectory()) walk(full, out)
    else if (entry.endsWith('.vue')) out.push(full)
  }
  return out
}

function rel(file) {
  return relative(ROOT, file).split(sep).join('/')
}

function styleBlocks(source) {
  const blocks = []
  const re = /<style([^>]*)>([\s\S]*?)<\/style>/g
  let match
  while ((match = re.exec(source))) blocks.push({ attrs: match[1], css: match[2] })
  return blocks
}

function templatePart(source) {
  const index = source.indexOf('<template>')
  if (index < 0) return ''
  const styleIndex = source.indexOf('<style', index)
  return styleIndex < 0 ? source.slice(index) : source.slice(index, styleIndex)
}

function count(source, re) {
  return (source.match(re) || []).length
}

function analyze(file) {
  const source = readFileSync(file, 'utf8')
  const blocks = styleBlocks(source)
  const css = blocks.map((block) => block.css).join('\n')
  const template = templatePart(source)

  const rawButtons = [...template.matchAll(/<button\b[^>]*>/g)].filter(
    (match) => !/\bclass\s*=/.test(match[0]),
  ).length

  return {
    hexStyle: count(css, /#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/g),
    colorFnStyle: count(css, /\b(?:rgb|rgba|hsl|hsla)\(/g),
    important: count(css, /!important/g),
    rawButtons,
    unscoped: blocks.filter((block) => !/\bscoped\b/.test(block.attrs)).length,
  }
}

const RULES = [
  { key: 'hexStyle', label: '硬编码十六进制色值（样式内）' },
  { key: 'colorFnStyle', label: 'rgb()/rgba()/hsl() 字面量（样式内）' },
  { key: 'important', label: '!important' },
  { key: 'rawButtons', label: '无 class 的裸 <button>' },
  { key: 'unscoped', label: '非 scoped 的 <style>' },
]

function emptyCounts() {
  return Object.fromEntries(RULES.map((rule) => [rule.key, 0]))
}

const files = SCAN_DIRS.flatMap((dir) => walk(join(SRC, dir))).sort()

if (UPDATE) {
  const filesMap = {}
  for (const file of files) filesMap[rel(file)] = analyze(file)
  writeFileSync(
    BASELINE_FILE,
    `${JSON.stringify({ version: 1, updatedAt: new Date().toISOString(), files: filesMap }, null, 2)}\n`,
    'utf8',
  )
  console.log(`已生成基线：${rel(BASELINE_FILE)}（${files.length} 个文件）`)
  console.log('请 review 基线变更；新文件基线必须全为 0。')
  process.exit(0)
}

const baseline = existsSync(BASELINE_FILE)
  ? JSON.parse(readFileSync(BASELINE_FILE, 'utf8'))
  : { files: {} }

const violations = []
const improved = []

for (const file of files) {
  const key = rel(file)
  const current = analyze(file)
  const previous = baseline.files[key] ?? null

  for (const rule of RULES) {
    const value = current[rule.key]
    if (!previous) {
      // 新文件：任何违规都直接失败
      if (value > 0) {
        violations.push({ key, rule: rule.label, current: value, baseline: 0, isNew: true })
      }
      continue
    }
    if (value > previous[rule.key]) {
      violations.push({
        key,
        rule: rule.label,
        current: value,
        baseline: previous[rule.key],
        isNew: false,
      })
    } else if (value < previous[rule.key]) {
      improved.push({ key, rule: rule.label, current: value, baseline: previous[rule.key] })
    }
  }
}

if (violations.length) {
  console.error('\n设计一致性检查未通过：\n')
  for (const item of violations) {
    console.error(
      `  ✗ ${item.key} · ${item.rule}：当前 ${item.current}，基线 ${item.baseline}${item.isNew ? '（新文件必须为 0）' : ''}`,
    )
  }
  console.error(
    '\n处理方式：\n' +
      '  1. 改用 styles/index.css 的设计令牌（var(--brand) / var(--panel) / var(--border) …）；\n' +
      '  2. 复用 common/ 组件或既有类名（settings-card / row-action / mode-capsule …）；\n' +
      '  3. 确实是图表调色板等例外，先在 design-baseline.json 里 review 计数，不要 --update 一把梭。\n',
  )
  process.exit(1)
}

const total = files.length
const summary = improved.length ? `，${improved.length} 项指标优于基线` : ''
console.log(`设计一致性检查通过：${total} 个文件${summary}`)
if (improved.length) {
  for (const item of improved) {
    console.log(`  ↓ ${item.key} · ${item.rule}：${item.baseline} → ${item.current}`)
  }
}
