/** 淋浴位状态：空闲 / 已预约 / 占用 / 保洁中 / 故障（与后端 FastAPI status 对齐） */
export type StallStatus = 'idle' | 'reserved' | 'occupied' | 'cleaning' | 'fault'

/** 故障类型（报修弹窗）。other 表示用户自定义问题 */
export type FaultType = 'water_temp' | 'showerhead' | 'drainage' | 'lock' | 'other'

/**
 * 故障类型 → 后端中文 reason 映射（后端固定枚举，api 层上报时使用）。
 * water_temp→水温异常、showerhead→花洒堵塞、drainage→水压不足、lock→门锁损坏。
 * other→自定义问题（reason 用 detail 填写，后端归为「其他」）。
 */
export const FAULT_REASON_MAP: Record<FaultType, string> = {
  water_temp: '水温异常',
  showerhead: '花洒堵塞',
  drainage: '排水堵塞',
  lock: '门锁损坏',
  other: '其他',
}

/** 故障类型选项 */
export const FAULT_TYPES: { value: FaultType; label: string }[] = [
  { value: 'water_temp', label: '水温异常' },
  { value: 'showerhead', label: '花洒故障' },
  { value: 'drainage', label: '排水堵塞' },
  { value: 'lock', label: '门锁损坏' },
  { value: 'other', label: '其他（自定义）' },
]

/** 淋浴位（隔间） */
export interface Stall {
  id: number
  /** 后端隔间编码，如 "F01" */
  stallId: string
  /** 编号，如 "F01"（兼容旧 UI 用 no 展示） */
  no: string
  status: StallStatus
  /** 所属分区名，如 "A区"、"B区" */
  zone: string
  /** 平面图坐标（栅格），x/y 为列/行 */
  x: number
  y: number
  /** 已使用秒数（后端占用位提供） */
  usedSeconds?: number
  /** 性别属性（后端提供，如 female/male） */
  gender?: string
  /** 水温仿真值（℃），由后端提供，供个性化统计使用 */
  waterTemp?: number
  /** 该隔间当前状态是否由仿真器产生 */
  isSimulated?: boolean
}

/* ================= 后端 DTO（snake_case，与接口文档一致） ================= */

/** GET /api/stalls 单个元素 */
export interface StallDto {
  stall_id: string
  status: StallStatus
  gender?: string
  used_seconds?: number
  /** 后补水温仿真字段（℃） */
  water_temp?: number
  /** 后端仿真隔离标记 */
  is_simulated?: boolean
}

/** GET /api/stats */
export interface StatsDto {
  total_stalls: number
  idle_stalls: number
  occupied_stalls: number
  cleaning_stalls: number
  fault_stalls: number
  queue_length: number
  usage_rate: number
  /** 预约中的隔间数（后端新增） */
  reserved_stalls?: number
  /** 全楼平均水温（℃） */
  avg_water_temp?: number
}

/** POST /api/queue/scan_checkout 响应 */
export interface CheckoutResultDto {
  message: string
  stall_id: string
  status: string
  /** 实际使用时长（秒） */
  duration_seconds?: number
  /** 是否有效样本：不足 2 分钟为 false，由算法端过滤 */
  is_valid?: boolean
  /** 是否为仿真数据 */
  is_simulated?: boolean
  /** 本次使用的平均水温（℃） */
  avg_water_temp?: number
}

/** GET /api/admin/pending */
export interface AdminPendingDto {
  fault_stalls: string[]
  cleaning_stalls: string[]
  pending_feedbacks: number
  queue_length?: number
  avg_water_temp?: number
}

/** GET /api/predict */
export interface PredictDto {
  queue_length: number
  idle_stalls: number
  avg_duration_used: number
  /** 预测等待秒数；全部隔间不可服务时为 null（不伪造有限值） */
  wait_seconds: number | null
  /** 预测等待分钟数；全部隔间不可服务时为 null */
  wait_minutes: number | null
  /** 拥挤度；不可服务时为 "unavailable" */
  level: 'low' | 'medium' | 'high' | 'unavailable'
  current_hour: number
  /** 可服务状态：A 有空闲 / B 暂满但可释放 / C 全部不可服务 */
  service_state?: 'A' | 'B' | 'C'
  /** 是否不可服务（active 模式下 C 状态为 true） */
  unavailable?: boolean
  /** 实际预测层：mvp_rule / v12_rule / statistical / ml / unavailable */
  prediction_layer?: string
  /** 预测状态：ok / degraded / unavailable */
  prediction_status?: string
  /** 降级原因（正常运行时为 null） */
  fallback_reason?: string | null
  /** 运行模式：off / shadow / active */
  mode?: string
}

/** GET /api/recommend */
export interface RecommendDto {
  level: string
  suggestion: string
  idle_stalls: number
  queue_length: number
}

/** POST /api/queue */
export interface QueueResultDto {
  ticket_id: string
  position: number
  estimated_wait: number
  stall_id?: string
  /** 首次等待时间（分钟）；不可服务时为 null */
  wait_minutes?: number | null
  /** 可服务状态 A/B/C */
  service_state?: string
  /** 是否不可服务（不返回伪造的有限等待时间） */
  unavailable?: boolean
  /** 实际预测层 */
  prediction_layer?: string
}

/** POST /api/feedback/fault 、/api/feedback/cleaning */
export interface FeedbackResultDto {
  message: string
  stall_id?: string
  reason?: string
}

/** 浴室分区（每区包含若干淋浴位） */
export interface Bathzone {
  name: string
  stalls: Stall[]
}

/** 浴室 */
export interface Bathhouse {
  id: number
  name: string
  area: string
  /** 拥挤度 0-100 */
  crowd: number
  queueCount: number
  /** 预计等待（分钟） */
  waitMinutes: number
  freeCount: number
  totalCount: number
  /** 水温 ℃ */
  waterTemp: number
  open: boolean
  /** 当前使用率 0-100（占用位 / 总位） */
  usageRate: number
  /** 翻台率：每小时完成人次 / 总位数 */
  turnover: number
  /** 淋浴位（平铺，含 zone） */
  stalls: Stall[]
  /** 分区分组（按 zone 聚合） */
  zones: Bathzone[]
}

/** 每日用水数据点 */
export interface WaterPoint {
  /** 小时，如 0、1、…、23 */
  hour: number
  /** 该时段用水人次 / 使用率 */
  usage: number
}

/** 排队号 */
export interface QueueTicket {
  id: string
  code: string
  bathhouseId: number
  bathhouseName: string
  status: 'waiting' | 'calling' | 'done' | 'canceled' | 'expired'
  /** 前面还有多少人 */
  ahead: number
  waitMinutes: number
  /** 是否不可服务（active 模式 C 状态）；为 true 时不展示伪造的等待分钟数 */
  unavailable?: boolean
  createdAt: number
  /** 有空位时直接分配的隔间编码（如 "F01"）。有值表示无需排队、直接前往该隔间 */
  assignedStall?: string
}

/** 分流推荐结果 */
export interface Recommend {
  reason: string
  distance: string
  bathhouse: Bathhouse
}

/** 未来等待时长预测（配合算法队友的 LightGBM 输出） */
export interface WaitForecast {
  /** 预测时间点，如 20:05 */
  times: string[]
  /** 预测等待（分钟） */
  waitMinutes: number[]
  /** 置信下界 */
  lower: number[]
  /** 置信上界 */
  upper: number[]
  /** 全部隔间不可服务：true 时序列为空，前端据此展示明确提示而非伪造曲线 */
  unavailable?: boolean
}
