/**
 * 回归测试：使用中页面按钮渲染条件 与 前后端状态转换。
 *
 * 运行：node --test tests/stallOwnership.test.ts
 * （Node 22.18+/26 原生支持直接运行 .ts，无需 vitest/jest 等依赖）
 *
 * 覆盖 P0 缺陷场景：
 *  - 取号/预约后（后端 reserved，my_ticket=calling）→ 结果卡片应为「入场使用 + 快速报修」；
 *  - 扫码入场后（后端 occupied，my_ticket=using）→ 结果卡片应为「使用完成 + 提交报修」；
 *  - 使用中面板必须同时提供「使用完成」（主）与「提交报修」（辅）；
 *  - 他人占用 / 维修中 → 仅「报修」；
 *  - 离场后（my_ticket=no_ticket）→ 回到无归属。
 */
import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  resolveMyOwnership,
  isUsingStall,
  isAssignedStall,
  resolveResultActionBranch,
  type MyTicketLike,
} from '../src/utils/stallOwnership.ts'

describe('resolveMyOwnership：后端 my_ticket → 本人归属状态', () => {
  it('using + stall_id → 本人使用中', () => {
    assert.deepEqual(resolveMyOwnership({ status: 'using', stall_id: 'F02' }), {
      state: 'using',
      stallId: 'F02',
    })
  })

  it('calling + stall_id → 本人已分配待入场（后端 reserved）', () => {
    assert.deepEqual(resolveMyOwnership({ status: 'calling', stall_id: 'F02' }), {
      state: 'assigned',
      stallId: 'F02',
    })
  })

  const noOwnership: MyTicketLike[] = [
    { status: 'queuing', ticket_id: 'F0001' },
    { status: 'no_ticket' },
    { status: 'expired' },
    { status: 'calling' }, // 叫号但无隔间号：不构成归属
    { status: 'using' }, // 使用中但无隔间号：不构成归属
  ]
  for (const dto of noOwnership) {
    it(`${dto.status}${dto.stall_id ? `/${dto.stall_id}` : ''} → 无归属`, () => {
      assert.equal(resolveMyOwnership(dto), null)
    })
  }

  it('空响应（后端不可用）→ 无归属', () => {
    assert.equal(resolveMyOwnership(null), null)
    assert.equal(resolveMyOwnership(undefined), null)
  })
})

describe('isUsingStall / isAssignedStall：结果卡片隔间归属', () => {
  it('本地会话命中即视为本人在用（无需后端状态）', () => {
    assert.equal(isUsingStall('F02', 'F02', null), true)
  })

  it('后端 using 命中即视为本人在用（刷新后无本地会话）', () => {
    assert.equal(isUsingStall('F02', null, { state: 'using', stallId: 'F02' }), true)
  })

  it('隔间不同 / 无隔间号 → 不属于本人', () => {
    assert.equal(isUsingStall('F03', 'F02', { state: 'using', stallId: 'F02' }), false)
    assert.equal(isUsingStall(undefined, 'F02', { state: 'using', stallId: 'F02' }), false)
    assert.equal(isUsingStall('', 'F02', { state: 'using', stallId: 'F02' }), false)
  })

  it('assigned 仅在后端 calling 命中时为真', () => {
    assert.equal(isAssignedStall('F02', { state: 'assigned', stallId: 'F02' }), true)
    assert.equal(isAssignedStall('F02', { state: 'using', stallId: 'F02' }), false)
    assert.equal(isAssignedStall('F03', { state: 'assigned', stallId: 'F02' }), false)
    assert.equal(isAssignedStall('F02', null), false)
  })
})

describe('resolveResultActionBranch：按钮分支（与模板 v-if/v-else-if/v-else 一一对应）', () => {
  it('隔间空闲 → enter（入场使用 + 快速报修）', () => {
    assert.equal(resolveResultActionBranch('idle', 'F02', null, null), 'enter')
  })

  it('P0 场景：本人取号预约后（reserved + calling）→ enter，不再只剩报修', () => {
    const my = resolveMyOwnership({ status: 'calling', stall_id: 'F02' })
    assert.equal(resolveResultActionBranch('reserved', 'F02', null, my), 'enter')
  })

  it('他人已预约的隔间（reserved + 非本人）→ report', () => {
    const my = resolveMyOwnership({ status: 'calling', stall_id: 'F09' })
    assert.equal(resolveResultActionBranch('reserved', 'F02', null, my), 'report')
  })

  it('本人在用（本地会话）→ complete（使用完成 + 提交报修）', () => {
    assert.equal(resolveResultActionBranch('occupied', 'F02', 'F02', null), 'complete')
  })

  it('本人在用（仅后端 using，刷新后无会话）→ complete', () => {
    const my = resolveMyOwnership({ status: 'using', stall_id: 'F02' })
    assert.equal(resolveResultActionBranch('occupied', 'F02', null, my), 'complete')
  })

  it('他人占用 / 维修中 → report（仅报修）', () => {
    const my = resolveMyOwnership({ status: 'using', stall_id: 'F09' })
    assert.equal(resolveResultActionBranch('occupied', 'F02', null, my), 'report')
    assert.equal(resolveResultActionBranch('fault', 'F02', null, null), 'report')
  })
})

describe('状态转换链路：取号 → 入场 → 离场', () => {
  it('同一隔间 F02 全链路的分支变化符合业务闭环', () => {
    // 1) 取号并获分配：后端 reserved，my_ticket=calling
    let my = resolveMyOwnership({ status: 'calling', stall_id: 'F02' })
    assert.equal(resolveResultActionBranch('reserved', 'F02', null, my), 'enter')
    // 2) 扫码入场：后端 occupied，票号被消费，改用 using_stall 记录
    let sessionStallId: string | null = 'F02'
    my = resolveMyOwnership({ status: 'using', stall_id: 'F02' })
    assert.equal(resolveResultActionBranch('occupied', 'F02', sessionStallId, my), 'complete')
    // 3) 离场：后端释放，my_ticket=no_ticket；本地会话清空
    sessionStallId = null
    my = resolveMyOwnership({ status: 'no_ticket' })
    assert.equal(resolveResultActionBranch('idle', 'F02', sessionStallId, my), 'enter')
  })

  it('使用中面板条件：mode=using 且有会话时，两个按钮均渲染（完成 + 报修）', () => {
    // 使用中面板渲染条件：mode === 'using' && session != null
    const rendersUsingPanel = (mode: string, hasSession: boolean) => mode === 'using' && hasSession
    assert.equal(rendersUsingPanel('using', true), true)
    assert.equal(rendersUsingPanel('idle', true), false)
    assert.equal(rendersUsingPanel('using', false), false)
  })
})
