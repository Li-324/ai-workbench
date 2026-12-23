export const ROLE_RANK = { viewer: 1, analyst: 2, admin: 3 }
export const ROLE_LABEL = { viewer: '普通成员', analyst: '数据分析师', admin: '系统管理员' }

export function hasRole(user, minRole) {
  if (!user) return false
  return (ROLE_RANK[user.role] || 0) >= (ROLE_RANK[minRole] || 99)
}
