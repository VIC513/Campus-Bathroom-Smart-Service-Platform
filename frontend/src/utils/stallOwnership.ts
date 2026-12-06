/**
 * 隔间归属与「结果卡片操作按钮」判定（纯函数，便于回归测试）。
 *
 * 背景（P0 缺陷根因）：取号/预约后后端把隔间置为 reserved，前端三态展示为「使用中」；
 * 此时 GET /queue/my_ticket 返回 status="calling"+stall_id（本人已分配、尚未扫码入场）。
 * 旧实现仅用本地 session（扫码入场后才有）判断 isMyUsing，导致「本人已分配/已入场」
 * 的隔间在结果卡片里只剩「报修」按钮，「入场使用 / 使用完成」缺失。
 *
 * 这里把「按钮渲染条件」抽成纯函数：结果卡片与使用中面板据此决定按钮分支，
 * 并可被 Node 内置测试 runner 直接断言（无第三方依赖）。
 */

/** 与后端 GET /queue/my_ticket 对齐的本人状态（仅取归属判定所需字段） */
export interface MyTicketLike {
  status?: 'no_ticket' | 'expired' | 'queuing' | 'calling' | 'using' | string
  stall_id?: string | null
}

/** 归一化后的本人状态：using=后端已核销占用；assigned=已分配待扫码入场；null=无 */
export type MyOwnership = { state: 'using' | 'assigned'; stallId: string } | null

/**
 * 把后端 my_ticket 响应归一化为本人归属状态。
 * - using + stall_id → 本人正在使用该隔间；
 * - calling + stall_id → 本人已被分配该隔间（后端 reserved）；
 * - 其余（queuing/no_ticket/expired/无 stall_id）→ 无归属。
 */
export function resolveMyOwnership(dto: MyTicketLike | null | undefined): MyOwnership {
  const sid = dto?.stall_id
  if (!sid) return null
  if (dto.status === 'using') return { state: 'using', stallId: sid }
  if (dto.status === 'calling') return { state: 'assigned', stallId: sid }
  return null
}

/** 结果卡片当前隔间是否为本人在使用（本地会话命中，或后端确认为 using 均可判定） */
export function isUsingStall(
  stallId: string | number | null | undefined,
  sessionStallId: string | number | null | undefined,
  my: MyOwnership,
): boolean {
  if (stallId === null || stallId === undefined || stallId === '') return false
  if (sessionStallId !== null && sessionStallId !== undefined && sessionStallId === stallId) return true
  return my?.state === 'using' && my.stallId === stallId
}

/** 结果卡片当前隔间是否为后端已分配给本人、但尚未扫码入场（后端 reserved） */
export function isAssignedStall(
  stallId: string | number | null | undefined,
  my: MyOwnership,
): boolean {
  if (stallId === null || stallId === undefined || stallId === '') return false
  return my?.state === 'assigned' && my.stallId === stallId
}

/** 结果卡片操作区按钮分支：enter=入场使用；complete=使用完成；report=仅报修 */
export type ResultActionBranch = 'enter' | 'complete' | 'report'

/**
 * 判定结果卡片应渲染哪组按钮（与 ScanView 模板的 v-if / v-else-if / v-else 一一对应）：
 * 1) 隔间空闲，或本人已分配待入场 → enter（入场使用 + 快速报修）；
 * 2) 本人正在使用该隔间        → complete（使用完成 + 提交报修）；
 * 3) 其它（他人占用 / 维修中）  → report（仅报修）。
 */
export function resolveResultActionBranch(
  stallStatus: string,
  stallId: string | number | null | undefined,
  sessionStallId: string | number | null | undefined,
  my: MyOwnership,
): ResultActionBranch {
  if (stallStatus === 'idle' || isAssignedStall(stallId, my)) return 'enter'
  if (isUsingStall(stallId, sessionStallId, my)) return 'complete'
  return 'report'
}
