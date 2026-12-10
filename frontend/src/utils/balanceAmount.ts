/** 余额调整的金额工具：以整数分计算，避免大额金额经 Number 转换丢失精度。 */

/** 解析带正负号、最多两位小数的金额，返回整数分；非法输入返回 null。 */
export function parseBalanceAmount(value: string): bigint | null {
  const text = value.trim()
  if (!/^[+-]?(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(text)) return null
  const negative = text.startsWith('-')
  const unsigned = text.replace(/^[+-]/, '')
  const [integer, fraction = ''] = unsigned.split('.')
  const cents = BigInt(integer || '0') * 100n + BigInt(fraction.padEnd(2, '0'))
  return negative ? -cents : cents
}

/** 将整数分转换为固定两位小数的金额字符串，不设置金额业务上限。 */
export function formatBalanceAmount(cents: bigint): string {
  const absolute = cents < 0n ? -cents : cents
  return `${cents < 0n ? '-' : ''}${absolute / 100n}.${String(absolute % 100n).padStart(2, '0')}`
}
