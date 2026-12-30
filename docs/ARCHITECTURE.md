# 架构与建模参考

下列图为供组员核对并自行建模的参考草稿，不声称为人工绘制的课程报告。

单社团 Django 应用：`accounts` 管理身份、会话和限流；`club.models` 持久化；`club.services` 为关键写操作统一校验、事务及状态入口；`club.jobs` 调度与事务发件箱；`club.views/forms` 提供两种角色的真实业务页面。没有 Django Admin 写入口。

```mermaid
flowchart LR
    M[成员与管理员] --> V[Django 页面表单]
    V --> S[统一业务服务]
    S --> P[(PostgreSQL)]
    S --> F[私有照片]
    W[后台调度] --> S
    W --> P
```

关键业务先锁 `Rule(pk=1)`，再锁申请、按稳定顺序锁物品。单社团规模下用明确串行化写操作保证紧急协商、审批、故障、取消和调整的一致性；不宣称大规模高并发性能。数据库另有排他、条件唯一、外键与合法区间约束。查询和推荐不占用资源。

| 模型组 | 职责 |
| --- | --- |
| User、LoginThrottle、AuthEvent | 身份、限流、登录审计 |
| Invitation、RegistrationReview | 邀请码摘要、有效期、名额与绑定信息，按申请版本保存审核决定和身份快照 |
| Category、Tag、Item、Accessory、SharingWindow | 类别、规格、实物、替代、附件和共享时段。Item.owner 为空表示社团物品 |
| Booking | owner 表示借用人，lender 表示选定方案的个人出借人。另记录用途、硬条件、数量、窗口、时长、排队时间和版本 |
| Plan、PlanItem | 选定设备和时间、规则版本、历史物品快照 |
| Occupancy | 正式计划占用，区别于实际借出 |
| Decision、Credit | 审批记录和供统计使用的计划时长。旧批次数据仅作历史留存 |
| UrgentRequest、UrgentConflict、UrgentEvidence | 紧急申请、原方案同意记录和私有证明图片 |
| Loan、Inspection、Photo | 逐件实物借还、检查快照、材料与私有照片 |
| TrustEntry | 每次记账的前后分数、实际变化、关联订单、唯一事件标识和申诉处理结果 |
| ItemPhoto、Item.favorites | 细节图片与成员收藏。共享日期存为北京时间开始日零点至结束日次日零点的左闭右开区间，兼容原有分段时段 |
| Fault、Audit | 异常维修过程与操作时间线 |
| Task、Notice、Rule | 可靠通知、私人消息、集中业务配置 |

```mermaid
erDiagram
    User ||--o{ Invitation : issues
    Invitation o|--o{ User : registers
    User ||--o{ RegistrationReview : applies
    User ||--o{ RegistrationReview : reviews
    User ||--o{ Booking : submits
    User o|--o{ Booking : lends
    User o|--o{ Item : owns
    Item ||--o{ SharingWindow : offers
    Item ||--o{ ItemPhoto : gallery
    Item }o--o{ User : favorites
    User ||--o{ TrustEntry : receives
    Booking o|--o{ TrustEntry : generates
    Booking ||--o{ Plan : revisions
    Plan ||--|{ PlanItem : includes
    Item ||--o{ PlanItem : selected
    Plan ||--o{ Occupancy : reserves
    Plan ||--o{ Credit : planned_minutes
    Booking ||--o{ Loan : physical_borrowing
    Item ||--o{ Loan : instance
    Loan ||--|{ Inspection : checked
    Inspection ||--o{ Photo : evidence
    Item ||--o{ Fault : issues
    Booking ||--o{ Audit : timeline
    User ||--o{ Notice : receives
```

```mermaid
stateDiagram-v2
    [*] --> pending: 提交方案
    [*] --> waitlisted: 主动候补
    waitlisted --> pending: 确认机会
    pending --> approved: 整组批准
    pending --> rejected: 驳回并说明原因
    approved --> in_use: 社团管理员确认借出
    approved --> handover: 个人物主交付并锁定实物
    handover --> in_use: 借用人确认整组收货
    handover --> cancelled: 双方确认未交付
    in_use --> in_use: 部分归还或个人物品申请验收
    in_use --> completed: 全部实际归还
    approved --> needs_adjustment: 异常失效并释放整组计划
    needs_adjustment --> approved: 确认新方案并获批
    needs_adjustment --> waitlisted: 保留需求候补
    pending --> cancelled: 取消
    approved --> cancelled: 未领用时取消
    waitlisted --> cancelled: 取消
    needs_adjustment --> cancelled: 取消
    approved --> expired: 结束仍未领用
    pending --> expired: 方案过期
    waitlisted --> expired: 所有窗口过期
```

主动调整时主申请仍保留有效 `current_plan`，新修订在 `proposed_plan` 等待审批；整体替换成功才生效。故障失效的旧方案保持 invalid，驳回调整不会恢复。in_use 不接受取消或未领用调整。运行状态、计划占用、实际借出分别记录；维修完成不等于归还。

参与者：成员、管理员、后台进程。关键交互：提交时用待审方案保留时段。审批再次检查角色、版本、资格和时段冲突，并在事务内保存正式占用、指标、审计和待投递事件。提交后 worker 处理通知。领用整组成功，归还逐件确认。

建议分工：A 负责账号、物品、故障、审计统计和部署；B 负责申请、版本、审批执行、占用、借还与照片；C 负责匹配、紧急预约、恢复推荐、候补和任务通知。三人共同维护公共模型、服务边界和测试。
