# 模型与额度
选模型、`sched task handover` 或排查额度时读取；动态模型清单/能力/默认锁定从 `sched project check --project P --json` 的 `dispatch_summary.models` 读取，不在文档维护静态副本。
## 1. 共享状态、自动刷新与交接
- 共用调度器状态目录下 `model-quota.json` 与 `quota-overrides.json`（默认路径可被配置覆写）；探针只读、脱敏、单写者；参数与默认超时以 `sched quota --help` 为准。
- 额度状态：`QUOTA_OK` 且 `available=true` 才确认可用；`UNPROBED` 仅表示未探测，不可据此判足或改选；`QUOTA_UNKNOWN` 不可派发；`QUOTA_EXHAUSTED` 必须阻断，`reset_at` 仅作提示，须标记后重探或经授权 `clear`。`sched quota status` 与派单链路已由底座自动单飞刷新过期快照，纯读缓存用 `sched quota status --no-refresh`（`sched status` 默认零刷新）；`sched quota mark-exhausted`/`clear` 按 `--help` 必填参数及授权使用。
- **自动刷新兜底与受阻处置**：仅当自动刷新在沙箱受限或持续探针报错时，按现役审批边界在宿主单次复核，确证耗尽再阻断（禁高频轮询/抢刷）；复核仍未知时记录原因并保留原模型约束，按 `WAIT_QUOTA` 处理。受阻 `WAIT_QUOTA` 复查；界面/全局耗尽 `QUOTA_STOPPED` 聚合报 ROOT，非完工；禁因快照耗尽强杀。只有配置允许的自动退让按调度器规则执行，禁止未批准模型或跨订阅顶替。
- 换模型由 ROOT 走 `sched task handover --project P --plan PLAN --task T (--model ID | --profile PROFILE) [--note TEXT]`：先核额度、撤旧代、停回读并复用 worktree，保留任务 ID 并增加代次，耗尽硬拒；参数与可用 profile 以 `sched task handover --help` 及 `dispatch_summary.models` 为准，不写死替代链或次数。撤资格/核停后再重启，保留 worktree 与进度。
