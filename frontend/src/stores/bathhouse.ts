import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import type {
  Bathhouse,
  CheckoutResultDto,
  FaultType,
  QueueTicket,
  Recommend,
  WaitForecast,
  WaterPoint,
} from '@/types'
import {
  getBathhouses,
  getBathhouse,
  takeTicket,
  reserveStall,
  cancelTicket,
  getRecommend,
  getWaitForecast,
  getWaterUsage,
  reportFault,
  fetchMyTicket,
  scanCheckin,
  scanCheckout,
  BATHHOUSE_ID,
  BATHHOUSE_NAME,
} from '@/api'
import type { MyTicketDto } from '@/api'
import { countStalls } from '@/mock/data'

/** 全局状态：浴室列表 + 我的排队 */
export const useBathhouseStore = defineStore('bathhouse', () => {
  const bathhouses = ref<Bathhouse[]>([])
  const myTickets = ref<QueueTicket[]>([])
  const loading = ref(false)

  /** 刷新浴室列表 */
  async function fetchBathhouses() {
    loading.value = true
    try {
      bathhouses.value = await getBathhouses()
    } finally {
      loading.value = false
    }
  }

  /** 拉取单浴室详情 */
  async function fetchBathhouse(id: number) {
    return getBathhouse(id)
  }

  /** 当前进行中的排队（取最新一张 waiting/calling 状态的票） */
  const activeTicket = computed(() =>
    myTickets.value.find((t) => t.status === 'waiting' || t.status === 'calling')
  )

  /** 取号 */
  async function takeTicketAt(bathhouseId: number) {
    const ticket = await takeTicket(bathhouseId)
    myTickets.value.unshift(ticket)
    return ticket
  }

  /**
   * 预约指定隔间：
   * 1) 调用 api.reserveStall 拿到票并把 ticket 加入 myTickets（/queue 可见）；
   * 2) 把 store.bathhouses 中对应隔间标记为 occupied，联动 UI 更新，重复点同一格不再可选。
   */
  async function reserveStallAt(bathhouseId: number, stallId: number | string) {
    const ticket = await reserveStall(bathhouseId, stallId)
    // 加入我的票夹
    const exists = myTickets.value.find((t) => t.id === ticket.id)
    if (!exists) myTickets.value.unshift(ticket)
    // 以「后端实际分配的隔间」为准：后端可能因并发把用户改派到其他空位
    const assigned = ticket.assignedStall ?? stallId
    const b = bathhouses.value.find((x) => x.id === bathhouseId)
    const s = b?.stalls.find((x) => x.id === assigned || x.stallId === assigned)
    // 后端预约后的状态是 reserved（待核销），前端保持一致；
    // 界面三态下仍归入「使用中」，等 WS 推送/核销后再变为 occupied
    if (s) s.status = 'reserved'
    return ticket
  }

  /**
   * 把后端票号状态同步到本地票夹：
   * - queuing → waiting，刷新前方人数；
   * - calling → calling，记录分配的隔间；
   * - using → 已扫码入场（票号已消费），本地活动票标记完成；
   * - expired / no_ticket → 将本地活动票标记为 expired。
   * 返回原始 dto，供排队页判断是否刚被叫号。
   */
  function applyMyTicketDto(dto: MyTicketDto) {
    const ticket = activeTicket.value
    if (dto.status === 'calling' && dto.stall_id) {
      if (ticket) {
        ticket.status = 'calling'
        ticket.ahead = 0
        ticket.waitMinutes = 0
        ticket.unavailable = false
        ticket.assignedStall = dto.stall_id
      } else if (dto.ticket_id) {
        myTickets.value.unshift({
          id: dto.ticket_id,
          code: dto.ticket_id,
          bathhouseId: BATHHOUSE_ID,
          bathhouseName: BATHHOUSE_NAME,
          status: 'calling',
          ahead: 0,
          waitMinutes: 0,
          createdAt: Date.now(),
          assignedStall: dto.stall_id,
        })
      }
    } else if (dto.status === 'queuing') {
      const ahead = Math.max(0, (dto.position ?? 1) - 1)
      // Phase 3：剩余等待优先用后端统一预测的 wait_minutes（分钟）；
      // 仅在字段缺失时回退旧的本地估算（每人约 3 分钟），避免与 /predict 口径矛盾。
      const unavailable = Boolean(dto.unavailable)
      const waitMinutes = unavailable
        ? 0
        : typeof dto.wait_minutes === 'number'
          ? Math.max(0, Math.round(dto.wait_minutes))
          : ahead * 3
      if (ticket) {
        ticket.status = 'waiting'
        ticket.ahead = ahead
        ticket.waitMinutes = waitMinutes
        ticket.unavailable = unavailable
      } else if (dto.ticket_id) {
        myTickets.value.unshift({
          id: dto.ticket_id,
          code: dto.ticket_id,
          bathhouseId: BATHHOUSE_ID,
          bathhouseName: BATHHOUSE_NAME,
          status: 'waiting',
          ahead,
          waitMinutes,
          unavailable,
          createdAt: Date.now(),
        })
      }
    } else if (dto.status === 'using') {
      // 已扫码入场：票号已被后端消费，本地仍等待/叫号的票标记完成，避免重复取号
      if (ticket) ticket.status = 'done'
    } else if (dto.status === 'expired' || dto.status === 'no_ticket') {
      // 后端已无有效票：本地仍在等待/叫号的票视为过号
      if (ticket) ticket.status = 'expired'
    }
  }

  /** 主动拉取一次我的票号状态（排队页轮询使用） */
  async function syncMyTicket(): Promise<MyTicketDto | null> {
    const dto = await fetchMyTicket()
    if (dto) applyMyTicketDto(dto)
    return dto
  }

  /** 刷新页面后从后端恢复自己的票号（排队中 / 已叫号） */
  let restoringTicket = false
  async function restoreTicket() {
    if (restoringTicket || activeTicket.value) return
    restoringTicket = true
    try {
      await syncMyTicket()
    } finally {
      restoringTicket = false
    }
  }

  /** 取消排队 */
  async function cancelMyTicket(id: string) {
    await cancelTicket(id)
    const t = myTickets.value.find((x) => x.id === id)
    if (t) t.status = 'canceled'
  }

  /** 拉取分流推荐 */
  async function fetchRecommend(fromId: number): Promise<Recommend> {
    return getRecommend(fromId)
  }

  /** 未来等待预测 */
  const forecast = ref<WaitForecast | null>(null)
  async function fetchForecast(bathhouseId: number) {
    forecast.value = await getWaitForecast(bathhouseId)
  }

  /** 报修：上报后端，并把隔间标记为「故障」以联动更新内存中的浴室数据 */
  async function submitFault(bathhouseId: number, stallId: number | string, type: FaultType, detail = '') {
    const b = bathhouses.value.find((x) => x.id === bathhouseId)
    const s = b?.stalls.find((x) => x.id === stallId || x.stallId === stallId)
    // 上报后端使用隔间编码（如 F02）；mock 回退时也能匹配本地隔间
    await reportFault(bathhouseId, s?.stallId ?? stallId, type, detail)
    if (s) s.status = 'fault'
  }

  /**
   * 扫码入场：先调用后端核销（reserved → occupied，并校验票号归属），
   * 成功后再把本地隔间标记为「使用中」。
   * 核销失败（票号不匹配 / 隔间已被占用）会抛错，由页面提示用户。
   */
  async function startUseAt(bathhouseId: number, stallId: number | string) {
    const b = bathhouses.value.find((x) => x.id === bathhouseId)
    const s = b?.stalls.find((x) => x.id === stallId || x.stallId === stallId)
    const code = String(s?.stallId ?? stallId)
    await scanCheckin(code)
    // 后端核销后状态为 occupied；本地允许从 idle 或 reserved 进入占用
    if (s && (s.status === 'idle' || s.status === 'reserved')) {
      s.status = 'occupied'
      s.isSimulated = false
    }
    // 核销时后端已消费票号：本地票根同步标记完成，
    // 避免「我的排队」仍显示叫号、也避免重复取消
    const ticket = myTickets.value.find(
      (t) => t.assignedStall === code && (t.status === 'waiting' || t.status === 'calling')
    )
    if (ticket) ticket.status = 'done'
  }

  /**
   * 扫码离场：通知后端释放隔间与使用者绑定，再把本地隔间恢复为空闲。
   * 有故障的场景走 submitFault（提交报修 + 标记维修）。
   */
  async function endUseAt(
    bathhouseId: number,
    stallId: number | string
  ): Promise<CheckoutResultDto | null> {
    const b = bathhouses.value.find((x) => x.id === bathhouseId)
    const s = b?.stalls.find((x) => x.id === stallId || x.stallId === stallId)
    const code = String(s?.stallId ?? stallId)
    // 离场不再限制最短时长：随时可走，由后端返回 is_valid 标记样本是否有效
    const result = await scanCheckout(code)
    if (s) {
      s.status = 'idle'
      s.isSimulated = true
    }
    return result
  }

  /** 每日用水高峰数据 */
  const waterUsage = ref<WaterPoint[]>([])
  async function fetchWaterUsage() {
    waterUsage.value = await getWaterUsage()
  }

  return {
    bathhouses,
    myTickets,
    loading,
    forecast,
    waterUsage,
    activeTicket,
    fetchBathhouses,
    fetchBathhouse,
    takeTicketAt,
    reserveStallAt,
    restoreTicket,
    syncMyTicket,
    cancelMyTicket,
    fetchRecommend,
    fetchForecast,
    fetchWaterUsage,
    submitFault,
    startUseAt,
    endUseAt,
    countStalls,
  }
})
