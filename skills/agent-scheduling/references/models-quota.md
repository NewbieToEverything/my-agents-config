# 模型与额度

选模型、`sched task handover` 或排查额度时读取本文件。

## 1. 共享状态与命令

- 共用 `~/.local/state/agent-scheduler/model-quota.json` 与 `quota-overrides.json`；探针只读、脱敏、单写者。
- `sched quota status|refresh` 查询/重探；`sched quota mark-exhausted|clear` 按需标记或授权清理；参数见 `sched quota --help`。
- 额度耗尽必须阻断；`reset_at` 仅作提示，须标记后重探或经授权 `clear`。未知/Copilot 缓存可用但不可派。

## 2. 模型与额度链

- **DeepSeek 链**：`ds-auto-zen`（免费/TUI limit）→ `ds-auto-go`（Go）→ `ds-auto-official`（不限额；余额异常阻断）。跨项目按请求起点跳过耗尽档，遵守 `allowed_models`/禁退让；free 耗尽可用 OpenCode，保留原链；Muse/SubQ 仅显式；Go 周/月耗尽不影响 rolling。
- **Vercel Hy4 High**：profile `vercel-hy4-high`，模型 `vercel/tencent/hy4-flash#high`，footer `Build · Tencent Hy4 Flash Vercel AI Gateway · high`。与 DeepSeek 并列后备（显式/`allowed_models`）。按 credits（`/v1/credits`、vercel/gateway）余额/Token Pass 判定；未知/耗尽阻断。
- Hy4 全局 worker 最多 1 会话；占用时其余等待报 `MODEL_SESSION_BUSY` 或改选 OpenCode DeepSeek，释放后自动续派。
- **订阅锁模**：Copilot `claude-haiku-5.5` low（补丁/单测/文档）；Codex `gpt-6-luna` low（攻坚/安全/夹具，状态栏 `GPT-6-Luna low`）；AGY `agy:gemini-helium` low（实施/构建）与 `agy:gemini-4-neon-high`（显示名 Gemini Neon (High)，effort high）并存。按额度/能力显式选择；耗尽停派，禁自动退让/未批准模型/跨订阅顶替。

## 3. 等待、耗尽与交接

- 受阻 `WAIT_QUOTA` 复查；TUI/全局耗尽 `QUOTA_STOPPED`，聚合报 ROOT，非完工；禁因快照耗尽强杀。
- 仅 DeepSeek 链自动接手（≤2 次）；其他由 ROOT 经 `sched task handover` 换模型，耗尽硬拒。
- `sched task handover --plan P --task T --model ID [--note TEXT]` 或 `--profile opencode-deepseek`：核额度、撤旧代、停回读并复用 worktree，保留任务 ID、增加代次；参数见 `sched task handover --help`。
- 撤资格/核停后再重启，保留 worktree 与进度。
