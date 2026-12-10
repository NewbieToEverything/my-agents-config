# R8-AMCLI 计划账本（ROOT: R8-AMCLI-ROOT / acbd9d27，上位 ROOT: 739ca5d8 main-opencode）

维护：本计划 ROOT 单一写入。workerid 全计划唯一，命名 `R8-AMCLI-Wnn-<slug>`。

## A. 评估短报（先行判定，2026-12-10 开工）

| 子命令 | CLI 化程度 | 判定依据 |
|---|---|---|
| `kill` | 全确定性，CLI 直做 | `agent-manager archive/kill <exact-id> --json` 已验证存在；`sessions --json` 字段含 id/name/status/running/archived/self/environment。保护清单、dry-run、逐项回读可硬编码可测。 |
| `audit` | 全确定性只读 | 复用旧 `audit_sessions.py` 逻辑（archived&&running、terminated-not-archived）；working-stale 只能标 UNKNOWN 嫌疑（列表状态可能陈旧，终判以 screen/readback）。 |
| `spawn`/`spawn-check`/`spawn-resume` | 包装，不重写 | 现行统一入口 `clipbridge/tools/spawn-worker.sh` 已含 footer 精确匹配、PENDING(exit10)/SENT JSON、幂等标记；CLI 只透传参数、定位脚本、解析/转发 JSON 与退出码，不复制判断逻辑，不重试、不 sleep。 |
| `poll-status` | 一发巡查，定时仍归原生 automation MCP | CLI（shell）不可达 OpenCode automation 状态；该项明确标 UNKNOWN 并给出 MCP 核查步骤（automation.list 按名找 `R8-AMCLI-fleet-poll`，看 status/runCount/lastRunAt/nextDueAt）。禁止 CLI 自建循环定时。 |

模型硬约束：全部 WORKER 经 `tools/spawn-worker.sh --environment muse-ember-free` 创建（footer `Build · Muse Ember 1.1 Free OpenCode Go · max`，MODELS.md 已验证），禁止其他模型/档位、禁止静默切换、跨档必须新会话。

安全不变式（CLI 硬编码）：精确 session ID；保护 self（`self=true`）、`main`/`main-*`、ROOT、`working`/`starting`/`waiting`、Hermes、远程、用户 `--keep`；禁名称模糊匹配（`--prefix` 仅用于按计划名前缀枚举候选、再逐个精确操作）、`pkill`、改状态库；kill 默认 dry-run，`--execute` 才执行；顺序 Archive→回读 archived→Kill→回读 running=false；逐项失败不中断其余、汇总退出码；kill 前重核状态无活动。

## 派单登记

| workerid | 子流 | 写范围（各自 worktree） | session id | 状态 |
|---|---|---|---|---|
| R8-AMCLI-W01-kill-audit | audit+kill 核心（单文件骨架） | `tools/agent-manager-cli.py` | 3db4ba23 | finished PASS（自测 65 checks exit0；W03 套件 11/16，余 5 待 W02 井入） |
| R8-AMCLI-W02-spawn-poll | spawn/spawn-check/spawn-resume/poll-status 包装模块 | `tools/amcli_spawn_poll.py` + `tests/test_spawn_poll.py` | 2134f4ae | finished（报告 msg 3372） |
| R8-AMCLI-W03-tests-docs-refs | fixture 测试套件、README 草案、clipbridge 引用机械替换 | `tests/`、`docs/agent-manager-cli.README.md`（草案）、clipbridge 主树 rules 文本替换（不 commit） | fdc11713 | finished |
| R8-AMCLI-W05-inbox | 增量：inbox-count + receive（peek 默认/--claim CAS） | `tools/amcli_inbox.py` + `tests/test_inbox.py` | d93bc0a1 | finished PASS（12 测试 exit0，真实库零写） |
| R8-AMCLI-W04-integrate | 集成为单文件、跑全测、装机冒烟 + 增补 receive 原子消耗/隔离实测/源码归位 | ROOT worktree `tools/agent-manager-cli.py`、`tests/`、README、settings-services 源码+软链、一次性冒烟会话建杀 | 6376c744 | finished PASS（三增补齐） |
| R8-AMCLI-W06-closeout-commit | 用户授权：删旧技能+两仓分主题提交+push | 主树/my-agents-config、settings-services（只本计划文件） | 137df85d | SENT/working |

巡检：原生 automation，每 75 秒一发，prompt 指向本 ROOT 会话；只读直属在途；清单见下行。automation id 见巡检记录。

## 巡检记录

- 2026-12-10 开工：已读 AGENTS.md（ROOT worktree 与主树）、clipbridge `rules/MODELS.md`、`SCHEDULING.md`、`PLAN_CLOSEOUT.md`、旧技能 SKILL.md + references/kill|poll|spawn.md + scripts/audit_sessions.py、`tools/spawn-worker.sh`。路径更正：实际为小写 `~/projects/clipbridge`。旧技能在主树为未跟踪目录 `skills/agent-manager/`（`~/.agents/skills/agent-manager` 软链指向它）；ROOT worktree 基线较旧无此目录。额度：按章程硬约束（muse-ember-free 已验证可多 worker），未跑 clipbridge 配额脚本（其写入 clipbridge docs/，不在本计划写范围）。
- 巡检定时器已注册：`R8-AMCLI-fleet-poll` = aut_25fc4ddc400123ixdnMkDIm9np，every 75 seconds，active，nextDue 2026-12-10T19:45:42+08:00。
- 首派首检：W01(3db4ba23)/W02(2134f4ae)/W03(fdc11713) 经统一入口创建均 PENDING/FOOTER_NOT_READY；read_session 核实 footer=`Build · Muse Ember 1.1 Free OpenCode Go · max` 后各 --resume 一次，均 SENT(model=MATCH, exit0)，复核 screen 三者均 working 生成中。直属在途=上述三者。
- 巡检（用户增量轮）：W02 finished——`tools/amcli_spawn_poll.py`(02ac86ee…) + `tests/test_spawn_poll.py`(b53e1cdb…) 落盘，18 测试全过 exit0，报告 msg3372，附真 poll-status 只读实跑。W03 finished——测试+fixtures 基线(集成前 exit1 符预期，失败单类：CLI 未集成)、README 草案 `docs/agent-manager-cli.README.md`(57fe177f…)、clipbridge 引用仅命中 PLAN_CLOSEOUT.md:45 一处已机械替换（主树原有 6 文件未提交改动已隔离对照）。W01 working 写文件中。在途=W01+新派 W05。
- 用户拍板（2026-12-10）：receive 须真正取回一条并把堆积清掉一条；安全的写库消耗（不使程序故障）可接受。ROOT 复核历史行：pending/Prune 只依赖 delivered_at；管理器投递更新有只置 delivered_at 一式。增补指令已发 W04（send msg 3380，排队待其 idle 后接单）：`--claim` 改为单事务单条 CAS 同时置 claimed_at+delivered_at=now_ns（守卫 claimed_at=0 AND delivered_at=0），退出 pending 待管理器 Prune 自然删除；禁写 dropped_at/read_at/body、禁 DELETE、禁代投递；默认 peek 只读不变。同步改测试与 README/--help 后重装重测，真实库仍禁 live --claim。用户追加授权：源码看不透可去隔离库实测（msg3382 已发 W04）：acceptance/b 两实例当前无运行 manager、跨实例切换被 launcher 拒绝，故优先真实二进制+临时 HOME 副本库拉隔离 manager 实测，原件只读；不可行则一次性会话实弹（章程 C），观察 claim 后是否仍原生投递，把推断改为实测结论。
- 增量派单 W05-inbox(d93bc0a1)：用户要求 CLI 增 inbox-count 与 receive（一次一条）。ROOT 实证（~/.local/bin/agent-manager 二进制 strings + state.db 只读 schema）：队列为 `session_inbox` 表，时间戳 Unix 纳秒 INTEGER（0=未发生）；pending=`delivered_at=0`（管理器原 COUNT SQL）；claim 为 CAS `UPDATE ... SET claimed_at=? WHERE id=? AND claimed_at=0 AND delivered_at=0`；投递完成才置 delivered_at/dropped_at，Prune 只删已投递。设计：count 只读；receive 默认 peek 不消耗，`--claim` 才以管理器自身 CAS 单事务认领一条，严禁置 delivered/删行/代投递；真实库禁写，测试用 fixture/副本库。W05 首创调用结果丢失（会话已建 idle、任务未发），核实 footer 后 --resume 一次 SENT exit0。

## 验收证据

- W05（d93bc0a1，PASS）：`tools/amcli_inbox.py` SHA256=c7beec79a5be913055fae662339d10aace8f169c88b2016b7f0043d9f4366eff、`tests/test_inbox.py` SHA256=a2e41cd7dab302a1f1d84ab539b6e13104f7c4bcc0e1eeb4b0559787af8e6d24（ROOT 复核一致）。`python3 -m unittest tests.test_inbox -v` 12 tests OK exit0（peek 零修改快照、claim CAS 成功/CLAIM_LOST exit3、缺库 exit1 不建库）；live 只读计数 acbd9d27 pending 先后 1→0，副本库 claim 演练 empty，真实库零写入。
- W01（3db4ba23，PASS）：`tools/agent-manager-cli.py` SHA256=020534baec5bf3f57dc978f7f6a652ea32b327b45b6aa2327c80afe886a41f57（ROOT 复核一致），版本 0.1.0。自带冒烟 65 checks exit0（假 am-bin 证明 dry-run 零调用、archive→kill 顺序、保护跳过、失败续跑）；对 W03 套件单跑 11/16 过，5 项为 spawn/poll 空壳待 W04 并入。注意裸 kill（无 ID 无 --prefix）枚举全部候选，收尾须用 --prefix 界定。
- W02（2134f4ae，finished）：`tools/amcli_spawn_poll.py` SHA256=02ac86eeceefd1b2b651f313c85c414a7b44d2ec81ea313f9a511c5b0f1f3908、`tests/test_spawn_poll.py` SHA256=b53e1cdb635a60ab3b80891cdcf366ea5978fb1ef5cf4b7faff9422531b61df2（ROOT 复核一致）。`python3 -m unittest tests.test_spawn_poll -v` 18 tests OK exit0；真 poll-status 只读实跑 exit0。
- W03（fdc11713，finished）：`tests/test_agent_manager_cli.py` SHA256=57fc8a3599679730c506dd775d5b85ead6bb86236fe6f39a167f20e71f420144、`tests/fixtures/sessions.json` SHA256=48282b31f1fdc152c72c8d903219a7ae07aba9547af78614ac26e4373e628d5c、`docs/agent-manager-cli.README.md` SHA256=57fe177f5e0334055e750cd4863972f2b818959c1b7e6d4a3ff70f440af817a1（ROOT 复核一致）。集成前基线 `python3 -m unittest discover -s tests -v` exit1/16 tests 全红，单类 ENTRY_MISSING（CLI 未集成，符预期）。clipbridge 引用：仅 PLAN_CLOSEOUT.md:45 一处机械替换为 agent-manager-cli 子句，旧引用 grep 零残留（主树原有 6 文件未提交改动，W03 已用 diff-of-diffs 隔离 `/tmp/opencode/clipbridge-plan-closeout-{baseline,after}.diff`）。
- W04 集成对齐点（W03 假定接口 vs W02 实现）：audit --json 键名 `total/archived_running/terminated_not_archived/unknown`；spawn-worker 定位环境变量 W03 用 `AGENT_MANAGER_CLI_SPAWN_WORKER`、W02 用 `SPAWN_WORKER_SH`——W04 须同时支持两者（后者优先或并列，按测试改齐）；spawn-check 位置参数 session_id；spawn-resume W03 按 `--session-id`、W02 按位置参数——W04 二选一统一且测试须全绿（建议支持位置与 --session-id 两种以免改测试）；kill 保护池含 archived&&running+working（仅 --allow-working-archived 纳入）；`--am-bin` 默认 agent-manager。
- W04 主任务（6376c744，PASS）：最终单文件 `tools/agent-manager-cli.py` 1490 行标准库，SHA256=9d21c492466aba193c320faf508d31dc71bcf820879cc5d23ab16073ceb26cf7，版本 0.1.0，已 cp 装机 ~/.local/bin/agent-manager-cli（两份 SHA 一致，ROOT 复核）。全测 `python3 -m unittest discover -s tests -v` Ran 46 tests OK exit0（W03 16+W02 18+W05 12）。live kill 冒烟：一次性会话 R8-AMCLI-W04-smoke(615634af) 经新 CLI spawn PENDING→resume SENT→finished→kill --execute→回读 dead/archived，复跑 already-released，无遗留进程（其 worktree 未处理，收尾另定）。PATH 只读核实：--version/--help/audit/inbox-count/receive peek 均 rc0。README +84 行（新章节+管理表一行）。
- W04 增补一（receive 原子消耗，PASS）：最终文件 SHA256=7cc45b0a7835e6ac787ffcdc5ce5e11974ad3c336dc3191dbbf5b51cdd23e9ce（源与 ~/.local/bin 两份一致，ROOT 复核）；`tests/test_inbox.py` SHA256=59dd12e5ff439e73bfccf4bd02797f4791d0d1f3e6a0543857a7107d86b184f4。ROOT 独立复跑 `python3 -m unittest discover -s tests` → Ran 48 tests OK exit0。增补二（隔离实测 claim 后管理器行为）W04 已接 msg3382、working 设计隔离 live 测试中。
- 用户指令（增补三，msg3386）：定版后源码归位 ~/projects/settings-services/agent-manager-cli/agent-manager-cli.py（新建子目录），~/.local/bin/agent-manager-cli 改软链指向它生效；已排队 W04 在增补二后执行并回执路径/软链/SHA/核实退出码。
- W04 增补二（隔离实测，PASS）：A 隔离实例临时 HOME 拉起不可服务（sessions 挂死>60s 已停，原件未写、残留已删）；B 一次性会话 73481682 实弹：标记消息 3385 入队 pending=1 → receive --claim 消耗（claimed==delivered=1796903953653219365）→ pending=0、message-status=delivered；会话 finished 后两次读屏标记出现 0 次、行未被管理器改动 → 实测结论：本机版本下消耗后不再原生投递（推断已改实测，Prune 时机/他版本仍标注未测）。一次性会话已 kill 回读 dead/archived。新 SHA256=1a757fd175998f0228cf30980e487df9bfe90f45db502980c3a84e2b2f4c92ef（源/装机两份一致，ROOT 只读复核），`tests/test_inbox.py` 788be51b…d888；ROOT 复跑全测 48 OK exit0。增补三（settings-services 归位+软链）W04 已接单 working。
- W04 增补三（源码归位软链，PASS）：最终源码 `~/projects/settings-services/agent-manager-cli/agent-manager-cli.py` SHA256=1a757fd175998f0228cf30980e487df9bfe90f45db502980c3a84e2b2f4c92ef（与 ROOT worktree 副本逐字节一致，ROOT 复核）；`~/.local/bin/agent-manager-cli` 已改软链指向它（readlink 核实），PATH 下 --version/--help/audit/inbox-count/receive peek 只读均 rc0；settings-services README 脚本导航表新增一行（该仓原有未提交行未碰）。另：重复指令（66bea74b 转达的同义放置要求）W04 已正确去重，未建第二份源码。
- 版本实证：本机 `agent-manager --version` = 0.50.0；全部 live 冒烟（spawn/kill/audit/inbox-count/receive peek+一次性会话 --claim 消耗）均对该安装版本执行，fixture 测试为版本无关逻辑层。
- 待填：旧技能移除（待用户点头）、git 提交（待用户决定）。
- 用户新增交付要求（已发 W04 msg3386/3387 排队，增补二后执行）：最终源码 cp 至 `~/projects/settings-services/agent-manager-cli.py`，`~/.local/bin/agent-manager-cli` 改为指向该文件的软链生效，核 readlink/SHA256/--version/--help/audit/inbox-count 只读验证。

## 收尾

- [x] WORKER 全部回执且证据落盘（W01/W02/W03/W05 + W04 三增补）
- [x] 用新 CLI `kill --prefix R8-AMCLI-W --execute` Archive+Kill 全部本计划 WORKER：done=7 failed=0 rc0；回读 5 WORKER+2 冒烟均 dead/archived/running=false（ROOT acbd9d27 未动）。系统余 archived&&running=2 为他计划 R8-P1 会话，只报不碰。
- [x] 巡检 aut_25fc4ddc400123ixdnMkDIm9np 已 pause（在途清空）。
- [ ] 旧技能目录+软链移除：待键盘用户点头（删除守门）；备份已备 `docs/agent-manager-skill-backup-20261210.tar.gz` SHA256=b628cab364b1eea3b42d045be7c7b18c81a844667b97，引用已全改指 CLI，点头即删两处（主树 skills/agent-manager/ + ~/.agents/skills/agent-manager 软链）。
- [x] 向 739ca5d8 回报（本轮发出）
- 不 commit、不 push、不动生产（git 提交等用户决定）。保留：615634af/73481682 冒烟 worktree（clipbridge-worktrees 下）与各 WORKER worktree 未回收，待收尾另行决定。
