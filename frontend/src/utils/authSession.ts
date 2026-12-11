/** 仅用于前端迟到响应隔离；JWT 是否可信及资源权限始终由服务端验签决定。 */
function tokenSession(token: string | null): { sub: string; stamp: string } | null {
  if (!token) return null
  try {
    const parts = token.split('.')
    if (parts.length !== 3) return null
    const encoded = parts[1].replace(/-/g, '+').replace(/_/g, '/')
    const bytes = Uint8Array.from(atob(encoded.padEnd(Math.ceil(encoded.length / 4) * 4, '=')),
      (character) => character.charCodeAt(0))
    const payload = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes))
    if (typeof payload.sub !== 'string' || !payload.sub || typeof payload.session_stamp !== 'string'
      || !/^[a-f0-9]{64}$/.test(payload.session_stamp)) return null
    return { sub: payload.sub, stamp: payload.session_stamp }
  } catch {
    return null
  }
}

/** 同一账号会话刷新保持相同标记；退出后重新登录的标记不同，不清除新凭证。 */
export function isSameLoginSession(before: string | null, after: string | null): boolean {
  if (before && before === after) return true
  const previous = tokenSession(before)
  const current = tokenSession(after)
  return previous !== null && current !== null && previous.sub === current.sub
    && previous.stamp === current.stamp
}
