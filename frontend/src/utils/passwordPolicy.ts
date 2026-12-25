/** 密码策略校验：与后端 AUTH_PASSWORD_MIN_LENGTH / AUTH_PASSWORD_REQUIRE_COMPLEXITY 对齐 */
export function passwordPolicyError(
  password: string,
  options: { minLength?: number; requireComplexity?: boolean } = {},
): string {
  const minLength = Math.max(6, Number(options.minLength ?? 6) || 6)
  if (password.length < minLength) return `密码至少 ${minLength} 位`
  if (password.length > 64) return '密码不超过 64 位'
  if (options.requireComplexity) {
    if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) return '密码需同时包含字母和数字'
  }
  return ''
}

export function passwordPolicyHint(options: { minLength?: number; requireComplexity?: boolean } = {}): string {
  const minLength = Math.max(6, Number(options.minLength ?? 6) || 6)
  return options.requireComplexity
    ? `至少 ${minLength} 位，需同时包含字母和数字`
    : `至少 ${minLength} 位`
}
