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

关键业务先锁 `Rule(pk=1)`，再锁申请、按稳定顺序锁物品。单社团规模下用明确串行化写操作保证公平、审批、故障、取消和调整的一致性；不宣称大规模高并发性能。数据库另有排他、条件唯一、外键与合法区间约束。查询和推荐不占用资源。

| 模型组 | 职责 |
| --- | --- |
| User、LoginThrottle、AuthEvent | 身份、限流、登录审计 |
| Category、Tag、Item、Accessory | 类别、规格、独立实物、替代关系、附件模板 |
| Booking | 用途、硬条件、数量、窗口、时长、排队时间、版本 |
| Plan、PlanItem | 选定设备和时间、规则版本、历史物品快照 |
| Occupancy | 正式计划占用，区别于实际借出 |
| Decision、Credit、FairBatch | 审批依据、分类周指标、批次快照 |
| Loan、Inspection、Photo | 逐件实物借还、检查快照、材料与私有照片 |
| Fault、Audit | 异常维修过程与操作时间线 |
| Task、Notice、Rule | 可靠通知、私人消息、集中业务配置 |

```mermaid
erDiagram
    User ||--o{ Booking : submits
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
    approved --> in_use: 整组领用
    in_use --> in_use: 部分归还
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

参与者：成员、管理员、后台进程。关键交互：提交不占用；审批再次检查角色、版本、条件和公平；事务内同时保存占用、指标、审计和待投递事件；提交后 worker 处理通知。领用整组成功，归还逐件确认。

建议分工：A 负责账号、物品、故障、审计统计和部署；B 负责申请、版本、审批执行、占用、借还与照片；C 负责匹配、公平、恢复推荐、候补和任务通知。三人共同维护公共模型、服务边界和测试。
