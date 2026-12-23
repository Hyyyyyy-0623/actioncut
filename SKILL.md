---
name: actioncut-jianying
description: "ActionCut（动作精剪）：当用户给出本地视频素材文件夹，要求识别全部事件/动作、保留重要动作、加速普通动作、删除多余动作，接入剪映并按指定要求剪辑，先给检阅方式、审核后封装成片时使用。支持递归扫描、逐帧接触表、AI 事件标注、规则 EDL、可编辑剪映草稿、本地审核门禁，以及审核通过后的 1080×1920 9:16 / 30fps / 6000kb 视频封装与实测校验。"
---

# ActionCut：动作精剪 → 剪映 → 审核 → 竖屏成片

ActionCut 是一套可复核的动作剪辑工作流：**先看懂素材里发生了什么，再决定剪哪里、多快、为什么；先让用户检阅，审核通过后才允许按规格封装。**

## 0. 不可违反的规则

1. **每次启用本 skill 都先交互式采集需求，只按用户本次给出的文件夹与要求剪辑。** 主动询问/提供窗口让用户给目标文件夹和剪辑要求（文本、Markdown/CSV/Excel 表格均可），并询问动作区分偏好；不要等用户主动想起补充，也不要拿演示素材或演示 brief 充当用户成片。用户明确说“细节你定/先按建议”时才可提出具体临时假设并据此继续。
2. **事件必须来自实际看过的画面。** `analyze` 给出的运动/静音仅是辅助信号，不能代替对 `analysis/Vxxx/sheet_*.jpg` 的逐张视觉阅读。不得凭文件名、运动量阈值或猜测编造动作。快动作/转场用更高 `--sample-fps`、指定 `--video-id` 或 `still --at` 抽帧复核。
3. **全时间覆盖。** `events.json` 的区间应首尾相接覆盖每条素材全部时长，包括空镜、等待、重复、失败重试、收尾；这些低价值区间标为 `redundant`/`context`，但不要留未检查的空洞。`validate-events` 会报告源时间覆盖率。
4. **三类动作的处理是硬规则：**
   - `important`：重要动作/关键情绪/不可遗漏信息，保留完整动作起落，通常 `speed=1`，不能为了凑目标时长删掉或偷偷加速/慢放。
   - `ordinary`：普通但有用的过程，保留动作逻辑，按 brief 在给定倍速范围内加速；不能删到只剩一帧或破坏过程。
   - `redundant`：空镜、等待、无信息重复、无推进的整理/失败重试等，直接从时间线删除。`context` 默认删除，只有 brief 明确要才保留。
5. **目标时长不可行就如实报告。** `plan` 写出 `target_check.feasible=false` 和 `warnings` 时，向用户解释最短/最长可达成范围及可选放宽项；不要擅自略过警告或违反用户优先级。规则只有在 brief 明确 `allow_drop_ordinary:true` 时才允许为时长舍弃低优先级普通动作。
6. **审核门禁不能绕过。** 你不能自己 `approve`、手写/篡改 `approval.json`、或把内部编码测试当成用户批准。只有用户看过当前预览并明确说“通过/可以封装”后，才可运行 `approve`（或让用户点击检阅页的通过按钮）。任何 EDL 或预览变更都会使旧回执失效：重新 `plan` → `render-preview`，再次等待用户审核。
7. **最终规格以实际测量为准。** 批准后运行 `export-final`，必须 `final/verification.json` 的 `ok=true`：H.264 / yuv420p、1080×1920、9:16、30fps、视频码流目标 6000 kb/s（实测在 ±5% 内且报告真实值）、AAC 48kHz 双声道、MP4 faststart。不要把预览或编码测试称作正式成片。

## 1. 环境

本 skill 目录记作 `$SKILL`。直接用它启动，无需复制其中的 `vendor`；接入剪映所需的本地原生编码/解码组件由 `vendor/jianying-tool/src` 提供。

需要：Windows（剪映专业版本机接入路径）、Python 3.10+（`numpy`、`Pillow`）、FFmpeg/FFprobe（含 `libx264`、`aac`、`atempo`）。在 DSH 中优先用已加载的 bundled Python（已带 Tkinter、python-docx、pypdf、openpyxl、python-pptx）。独立 Python 可另装 `requirements-intake.txt` 中的文档读取可选依赖；Tkinter 不可用时在对话直接问文件夹/要求。

```powershell
$SKILL = "C:\path\to\actioncut"  # 改为实际克隆目录
$env:PYTHONPATH = "$SKILL;$env:PYTHONPATH"
# 如果 ffmpeg/ffprobe 不在 PATH，指向本机可执行文件：
$env:ACTIONCUT_FFMPEG = "C:\path\to\ffmpeg.exe"
$env:ACTIONCUT_FFPROBE = "C:\path\to\ffprobe.exe"
python -m actioncut doctor
```

也可用 `scripts/actioncut.ps1 <子命令...>`（或 `scripts/actioncut.cmd`）。若 PowerShell 执行策略阻止运行 ps1，用 `powershell.exe -ExecutionPolicy Bypass -File "$SKILL\scripts\actioncut.ps1" <子命令...>` 或直接走 `python -m actioncut`。`doctor` 应显示 FFmpeg/Pillow/numpy 以及剪映 `installed_version`、`codec_dir` 均可用。

剪映路径自动探测 `JIANYING_INSTALL_ROOT`、常见安装位置/注册索引；非默认安装可设置 `JIANYING_INSTALL_ROOT`、`JIANYING_DRAFT_ROOT`。不要让剪映在生成/注册草稿时运行：其内存索引可能覆盖外部改动。

## 2. 标准流程（在项目目录 `$P` 中作业）

### ① 采集需求并检索素材

先确认：
- **目标文件夹**（本地绝对路径）及是否递归（默认递归，自动跳过隐藏目录/项目输出目录）。
- **剪辑要求**：成片主题；目标时长及时长模式（`at_most` 上限或 `exact`）；哪些动作/人物/信息必须保留；哪些属于冗余；普通动作速度或范围；是否保留原声；构图用 `crop` 焦点裁切还是 `blur_pad`；是否需要竖屏聚焦某主体。用户没指定时，只给“建议默认值（如普通动作 1.5×、上限 2×）”并在 brief 中记为待确认假设，不悄悄变成硬性要求。
- **动作区分方式**：先问用户是否已有“重要/普通/多余”的判断规则；若没有或说看完素材再定，则在第③步生成动作确认单引导确认。**每次使用 ActionCut 都必须先做这段询问，即使上一轮别的项目已经给过偏好也不能直接沿用。**

**方式 A：文件夹/需求采集窗口（推荐，用户在本机桌面时）**

```powershell
# 可后台打开；窗口关闭/提交后进程结束，$P\intake.json 保存原文、导入文件名、动作引导偏好
python -m actioncut intake --output "$P\intake.json" --title "可预填标题"
# 也可 --folder "可预填的文件夹"；用户点“浏览文件夹…”用系统目录选择框；要求可粘贴或导入 txt/md/docx/pdf/xlsx/csv/tsv/pptx
```

窗口打开后告知用户“已打开 ActionCut 需求采集窗口，请选择文件夹并填写/导入要求，提交后回复我”。若桌面窗口不可用，直接改用方式B在对话里问。

**方式 B：在对话中直接询问（任何界面都可用）**，一次问清但别审讯式连问：

> 为了按你的要求剪，请给我：① 目标素材文件夹路径（是否含子文件夹）；② 成片要求——可贴一段文字，或贴/上传表格（列名可用“要求项/具体要求/优先级/备注”或“动作类型/判断线索/期望处理/倍速上限/例外”）；③ 动作怎么区分：有没有必须先列出的重要动作，普通动作可接受到多少倍速，哪些算多余动作。若还没有动作规则，我可以先看素材列出候选事件，再让你确认重要/普通/多余。

- **文本要求**：保留用户原文到 `intake.json`/`requirements.original.txt`，在 brief 的 `notes` 引用关键要求，不曲解。
- **文档/表格要求**：窗口导入和 `read-requirements` 支持 `.txt/.md/.json`、Word `.docx`、带文字层的 `.pdf`、Excel `.xlsx/.xlsm`、CSV/TSV、PowerPoint `.pptx`。Word 保留标题/列表并读取表格；PDF 按页提取文本，纯扫描图片型 PDF 无文字层会明确报错要求 OCR/粘贴，不能假装已读；旧式 `.doc/.xls` 会提示另存。可先转成可读 UTF-8 文本再解读：`python -m actioncut read-requirements --file "<要求.pdf/docx/xlsx>" --out "$P\requirements.normalized.md"`。清晰列如“时长≤60s / 重要=进球画面 / 普通=带球过程1.5× / 删除=庆祝后走路”。如果表头和字段有歧义，先问；不要自己填错列。数量/质量/目标优先级互相冲突时列出冲突请用户选。
- 用户说“先按你的建议/你来定”是明确委托：给出具体假设（如普通1.5×初始、最高2×、不固定时长、保留原声）并写进 brief，再继续；未获委托时不能把建议冒充要求。
- 若文件夹/关键要求仍缺：只问缺失项，不启动演示项目假装其素材；已有明确测试文件夹则直接用，不要重复索要已给的路径。

```powershell
python -m actioncut scan --source "D:\素材文件夹" --project "D:\work\project-x" --name "项目名"
# 若已用 intake 窗口保存到 $P\intake.json，可省略 --source/--name 自动读取
```

输出 `project.json`、`source_index.json`（`V001…`、时长、画幅、fps、是否有音轨）。若扫描不到或 ffprobe 失败，先解决路径/权限/文件损坏。

### ② 做客观预分析（不替代视觉阅读）

```powershell
python -m actioncut analyze --project $P --sample-fps 1 --motion-fps 4
# 快动作：只针对该素材提高采样密度
python -m actioncut analyze --project $P --video-id V002 --sample-fps 2
# 边界/主体细节看不准时抽高清静帧
python -m actioncut still --project $P --video-id V001 --at 12.35 --out $P\analysis\check_12_35.jpg
# 长素材分层细查：对候选源区间生成独立的高密度接触表，不覆盖先前的全片粗筛
python -m actioncut inspect-range --project $P --video-id V002 --start 180 --end 340 --interval 1
```

每条素材生成 `analysis/Vxxx/signals.json`（低分辨率运动曲线、音频 dB、静音区间、疑似切点、活动窗）和带时间码/帧号的 `sheet_01.jpg…`。`motion_level` 只是相对参考：缓慢的重复整理也可能被加速/删除，关键动作也可能只是一瞬间的手部小动作，**必须读图**。

### ③ 阅读全部接触表 → 写全事件清单

使用可读图片的视觉工具逐张打开所有 `sheet_*.jpg`（不是只看第一张；按时间顺序）。时间码以接触表标签为准，边界不稳时用更高帧率表或 `still` 细看。然后写 `$P\events.json`：

```json
{
  "events": [
    {
      "id": "E001", "source_id": "V001", "start": 0.0, "end": 3.2,
      "description": "画面实际发生的事件/动作，客观具体，含起止结果",
      "role": "redundant", "importance": 1,
      "flags": ["empty_shot", "idle"],
      "focus": {"x": 0.5, "y": 0.5}, "confidence": 0.95
    },
    {
      "id": "E002", "source_id": "V001", "start": 3.2, "end": 8.0,
      "description": "普通动作的完整起止过程",
      "role": "ordinary", "importance": 3, "flags": ["walk_in"],
      "focus": {"x": 0.5, "y": 0.5}, "confidence": 0.93
    }
  ]
}
```

- 事件区间在同一素材内不得重叠；`start < end` 且不超出素材时长。`id` 唯一；每条素材事件必须覆盖到 `duration`。
- `importance` 1–5：5=不可替代的决定性瞬间；4=重要动作；3=有意义的普通过程；2=弱信息/可压缩；1=空镜/等待/无信息。`role` 必须显式写清；`description` 写看到的事实，不写空泛的“精彩片段”。
- `flags` 可用 `key_action, peak, approach, run, waiting, idle, empty_shot, repetition, reset, walk_in, exit` 等帮助复核。
- `focus` 为 crop 时希望留给观众的主体中心归一化位置（0–1）。默认0.5；主体贴近边缘/连续移动时按事件设焦点，或对全幅都很重要的段显式设置 `"framing":"blur_pad"`（该段完整画面放入竖屏，上下模糊衬底）。此设定是建议，不是宣称自动跟踪。
- 一份素材可以标多个独立事件；如果两动作同时发生但属于同一叙事单元，可合并为一个更完整的描述。不要漏掉片头/片尾/等待/失败重试。

```powershell
python -m actioncut validate-events --project $P --events $P\events.json
```

必须通过校验；再看覆盖率输出，若 `⚠️ 未标注区间` 需回去看图补事件或确认遗漏。

### ③-B 动作区分引导（真实用户任务必须先做）

`events.json` 初稿里的 `role/importance` 只是 AI 的**初步判断**。除非用户已在要求里明确授权“动作分类全由你决定/直接按你的判断”，否则先：

```powershell
python -m actioncut guide-events --project $P --events $P\events.json
```

生成 `plan/action_confirmation.md`（对话用表格）与 `plan/action_confirmation.csv`（Excel 可编辑确认表，UTF-8-SIG）。把**紧凑的重点表**发给用户而不是只丢文件：
- 列出所有“初步重要”的动作、可能误判的边界动作、所有建议删除段以及预计被删时长/剩余时长；
- 每个给 ID、源时间、看到的具体动作、初步类别、建议处理（原速/加速区间/删除），并标出最不确定的 3–8 个；
- 问：“请确认以上重要/普通/多余的划分；可回复‘同意’或按 ID 修改，例如 E012 重要、E045 删除、普通动作最高1.5×。” 文件较大时可同时给 `action_confirmation.csv` 路径让用户直接编辑“用户确认”列。

**等待用户回复后**：
- 文字回复：按 ID/描述改 `events.json` 的 `role`、`importance`、`flags`、边界/描述，并记录用户确认内容（如 `role_source:"user_confirmed"`）。
- 用户交回表格：`python -m actioncut apply-confirmation --events $P\events.json --table "<已填确认.csv/xlsx>" --out $P\events.json`。表支持 `重要/普通/多余/删除/保留原速/同意/原速` 等值；空白=同意初判；没有列出的细微倍速/取景要求再写进 brief。
- 用户说“都同意/按你的建议”：记为 `user_confirmed: all_suggestions`，保留当前分类即可。之后 `validate-events` 再校验一次并进入 brief/plan。

### ④ 写剪辑 brief

`$P\brief.json` 来自用户原话。示例结构（不要照搬演示数值，除非与用户要求一致）：

```json
{
  "title": "成片标题",
  "theme": "用户要求的主题/风格（原文关键点）",
  "target_duration": 30.0,
  "target_tolerance": 0.1,
  "target_mode": "at_most",
  "allow_drop_ordinary": false,
  "speed_range": [1.0, 2.0],
  "policy": {
    "important": {"action": "keep", "speed": 1.0},
    "ordinary": {"action": "speed", "speed": 1.5, "adjustable": true, "min_speed": 1.0, "max_speed": 2.0},
    "redundant": {"action": "drop"},
    "context": {"action": "drop"}
  },
  "keep_original_audio": true,
  "framing": "crop"
}
```

- `target_mode:"at_most"`：可以短于目标；`exact`：必须贴近目标，否则报告不足。`target_duration:null` 表示不限制。
- `ordinary` 的 `speed` 是初始倍率，`adjustable:true` 允许为达成上限在 `max_speed` 内整体提高普通动作速度；重要动作始终不参与提速/降速凑时长。若要用户指定的特殊慢动作，明确写 `allow_slow_motion:true` 或直接保留1×并在备注说明。
- `allow_drop_ordinary:true` 只在用户明确允许“时长优先时舍弃低优先级普通动作”时使用；默认 `false`。
- `keep_original_audio:false` 会静音原声但保留净空音轨以保证封装音轨规格；需要额外 BGM/字幕/花字等未内置的创作要求，先说明当前版本仅支持动作精剪/倍速/取景/原声，不擅自添加。

### ⑤ 生成可审阅的剪辑方案

```powershell
python -m actioncut plan --project $P --brief $P\brief.json --events $P\events.json
```

读 `plan/decision_report.md`、`plan/edl.json` 摘要与 warnings：
- 应有 `important` 段全部保留且 `speed=1`；`ordinary` 段在范围上限内加速；`redundant` 进 `dropped`；`summary.output_duration` 符合目标/上限；`target_check.feasible=true`。
- 若输出 “无法达到目标时长”：把 feasibility、当前最短时长（`shortest_under_policy`）、删了/没删什么明确告诉用户，请其在“放宽时长上限 / 提高普通倍速上限 / 允许舍弃低优先级普通动作 / 增加素材”中选；改 brief/events→重跑。不要自己伪装达成。
- 若覆盖警告/under_target exact：按第0节处理。

### ⑥ 渲染预览、发布检阅页、启动本地链接

```powershell
python -m actioncut render-preview --project $P
# 后台保持运行；只绑定 127.0.0.1，不上传素材：
python -m actioncut serve --project $P --port 8765
```

向用户给出：
- 本地检阅页 `http://127.0.0.1:8765/`（若端口被占用换一个空闲端口并给实际链接；也可直接打开 `$P\review\index.html`，但页面上的“通过/退回”按钮需要 serve 才可写入回执）。
- 备选直接打开 `$P\review\preview.mp4`；决策明细 `$P\plan\decision_report.md`；证据 `$P\review\index.html` 的分析依据接触表。
- 一句话说明待审重点：重要动作是否完整、普通动作加速后是否自然、被删的冗余是否有误删、目标时长是否满意；当前状态“待你审核，通过前不会封装最终成片”。

预览是便于快速检阅的版本，不是最终成片。**用户最新确认：粗剪和后续改要求都在剪映中完成，但检阅页要保留时长控制、自动重剪需求入口、冗长统计与原则说明，并清晰展示修改进度“未提交 / 修改中 / 已修改 vN”。** 不要再次把这些控件删掉。

**推荐：剪映粗剪 → 极简检视页**
1. 按 `jianying-create` 技能用剪映 MCP 的 `kind:"editor"` 完成粗剪（首次必须完整告知数据与积分消耗；用户要求修改需求时把新要求作为追加指令发到原工程绑定会话，不要自写剪映草稿或电脑接管）。
2. 剪映任务终态后按回执调用有效 `preview_video`；用户要“更新到界面用于检视”时用 `export_video(kind:"editor", projectId, confirmed:true, ...)` 导出720P/30fps检视代理。仅用回执 status=ready 的实际文件。
3. 调用 `actioncut.jianying_review.publish_jianying_review(project_dir, exported_video, title=..., project_id=..., project_name=..., timeline_id=..., timeline_name=..., task_id=..., clip_count=..., target_seconds=..., applied_summary=[...])`。
   它把剪映导出文件作为 `review/preview.mp4`、生成poster和抽帧总览、写 hash 绑定的 manifest/项目记录，并发布 `review_jianying_template.html`（视频+核心指标+8项冗余统计+原则与逐条规则+时长控制/自动重剪入口+修改进度条+审核表单）。它**不伪造逐段EDL**，因为原稿由剪映掌握；只把真实剪映导出作为审核对象。
4. 用同一个 `actioncut serve --project <剪映检视项目> --port <port>` 提供本地链接即可；对应前端也支持 Range 视频拖动。审核通过前仍不进行最终封装。
5. **修改进度/版本**：初始是 `unsubmitted`（未提交，当前 v1）。用户提交文字修改或时长自动重剪需求后，`/api/revision` 写 `revisions/state.json` 为 `modifying`（页面实时轮询显示修改中、请求ID、目标 vN、已用时）；提交会归档旧 approval。剪映实际处理并重新导出后调用同一个 `publish_jianying_review(...)`（默认 `advance_revision=True`），若存在待处理需求自动升为下一版本 `vN` 且状态 `modified`（已修改 vN）。仅为更新UI重新发布未完成任务时必须传 `advance_revision=False`，绝不虚报版本完成。状态期间只允许一个 modifying 请求。自动重剪入口只把带目标的时长需求记入流程，不本地偷偷替换预览。
6. **全部历史意见**：`list_revision_requests` / `GET /api/revisions/history` 返回所有提交过的请求，页面常驻“以往修改意见回顾”。每条含原话、提出人、提交/完成时间、原始起始版本→结果版本、结果说明；部分满足用 `revision_partial=True, revision_result_note=...` 标为 `partial`，界面显示“部分修改 · vN”，不能写成全部完成。请求历史不可覆盖；从部分版本继续同一意见用 `resume_partial_revision` 并在下一版发布时完成。
6-B. **展示已提交的全部剪辑要求（测试/检视必做）**：`python -m actioncut requirements --project $P`（或 `--json` / `--out <文件>`）与 `GET /api/requirements` 会按提交顺序汇总并完整展示：初始文字需求（`intake.json`、`requirements.normalized.md`）、结构化 `brief.json` 逐项要求、本版实际采用的逐条剪辑要求（`applied_summary`）、所有已提交的修改意见（含时长自动重剪参数、提出人、时间、版本与部分完成说明）以及审核退回意见；重复提交按原样保留并标注，不合并、不截断。检阅页常驻「已提交的全部剪辑要求」区块并随新提交实时刷新，旧的「以往修改意见回顾」与时长控制等控件同时保留。每次测试或交付检视时，先把这份完整清单展示给用户，再展示版本结果，不能只报最近一条或只报本版规则。剪映回执明确列未核实/选择缺口时必须向用户说明并请其决定放宽上限、授权删减或接受部分候选，不能自行宣称“保留所有”已实现。
7. **素材跨日期时必须拆成多工程**：不要因为文件名里带“-1/-2”就合成一条。先按素材名中日期分组（如10.14-1与10.14-2同组；10.19、10.27、11.1各一组），日期组之间绝不混用素材。每个日期独立新建剪映 editor 工程并各产出一条≤180s竖屏成片（用户要求“每天的素材生成一条视频，3分钟以内”是硬约束，优先于旧合并版230/360/390s目标）。各子工程分别用 `publish_jianying_review` 发布，通常按其 `review_url` 用不同本机端口服务。
8. **多日期入口**：用 `multi_review.publish_dates_gallery(parent_dir, dates, archive_project=旧合并项目)` 生成 `review_dates_template.html` 总览。`dates` 条目包含 slug/date/project/source_files/review_url；输出总览默认同屏四个竖屏播放器、时长/段数/画幅/仅用素材/回执取舍，并带日期标签筛选单看、独立审核页入口。旧合并版不要丢：`archive_project` 会把它的全部历史意见放在总览底部“已归档”供回顾。若新日期组尚无结果不要生成假视频；等每条真实导出并校验后再发布。

**ActionCut自渲染检阅页联动（保留于内部回退版本）**：
- 点成片输出时间线的任意片段 → 上方成片预览 `currentTime` 跳到该段起点附近并播放，高亮成片块及对应原素材事件。
- 点原素材事件块（或事件表行）：若该事件剪入成片，跳到对应成片时间；若已删除，监视窗口自动切为“原素材片段”模式，用 `/source/Vxxx` 的 HTTP Range 直播原始素材到事件起点。也可以先点监视窗口下方“原素材片段”，再点任意原素材块查看原片片段。窄块不显示截断文字，用悬停 tooltip 看完整信息。
- `apply_duration_change` 仍保留于 ActionCut 自渲染内部回退；在剪映检视路径的时长/自动重剪按钮走 `/api/revision` 修改请求与进度流程。改需求必须回到剪映任务并在完成后重新导出、发布新检阅页；若剪映旧会话失效，先向用户说明并取得明确选择才可切换新会话。

### ⑦ 根据用户反馈修订 / 审核

- 用户退回或提具体意见：只改对应 brief（倍速/时长/政策）或 events（动作边界/角色/描述/构图）。每次变更后顺序重跑 `plan` → `render-preview`，旧回执自动变 `stale`，再请用户看新版本。`review/decision.json` 是上一版回执，当前状态看 `actioncut status --project $P`。
- 用户明确通过后：检查 `review_manifest.json` 的版本指纹；可让用户在检阅页点“通过并允许封装”。也可由你记录其明确批准：
  ```powershell
  python -m actioncut approve --project $P --reviewer "用户指定的审阅人/称呼" --note "用户原话/批准范围"
  ```
  **禁止在用户未明确批准时调用 approve/点通过，也不要改 approval.json 绕过。**

### ⑧ 只在批准后封装 1080p 成片并核验

```powershell
python -m actioncut export-final --project $P
# 可另 --output 指定文件；默认写 $P\final\ActionCut_final_1080x1920_30fps_6000k.mp4
```

`export-final` 会再次验证当前 EDL 的 SHA-256 与批准回执一致、批准为通过，才渲染。完成后检查 `final/verification.json` 的 `ok:true` 与 `final/final_report.md`。实测视频码流会有编码器的小偏差（目标 6000 kb/s，验收窗口约 5700–6300 kb/s，报告实际值；不是假称正好 6000000 bps）。把成片、校验报告和最终实际参数/时长/大小告知用户。

如导出失败：先读 `logs/render_final.log` 与 `verification.json` 的失败项修复（如缺磁盘/编码器不支持），批准仍然有效只要 EDL/预览哈希未变；不要重剪内容绕过审核。重新封装后可再次 verify。

### ⑨ 接入剪映的可编辑工程（可选但在本工作流推荐）

在方案稳定后（最好预览发布后，仍在剪映关闭时）：

```powershell
python -m actioncut jianying-build --project $P --name "项目名-动作精剪" --register
```

- 生成真实剪映草稿目录到 `D:\JianyingPro Drafts\<name>`（自动探测，非默认用 `JIANYING_DRAFT_ROOT`），含自带媒体副本、封面、1080×1920 / 9:16 / 30fps 画布；`main_video` 上按 EDL 写入片段源区间、时间线位置、倍速与原声，并为中心裁切设置 clip 缩放/偏移，方便在剪映继续调整。这是原生草稿，和 FFmpeg 最终封装各司其职。
- `--register` 会在项目 `logs/root_meta_info.backup_*.json` 备份剪映首页索引后，把草稿登记到剪映首页列表；剪映必须关闭，缺失权限/运行中会报错而不是冒险改。不要覆盖同名已有草稿（换 `--name`）。`plan/jianying_project.json` 记录草稿路径、片段时间表、doctor/inspect 回读和 `framing_transforms`。
- 此流程用剪映自带 `videoeditor.dll` 的原生格式/校验组件及草稿层接入，**不依赖鼠标自动化**；是否能在剪映界面成功打开/导出仍建议作为人工确认步骤。剪映若升级导致其重新加密草稿，读取可用其原生扩展；不要破坏用户已有草稿/索引。若 `jianying-build` 失败，先把错误告知用户并保存其他产物；不要把未校验的草稿说成已接入。
- 剪映草稿是供继续编辑的副本；正式成片以批准后的 `export-final` 实测封装为准。若用户要求最终导出必须由剪映 UI 亲自完成，需要另用可用的桌面控制/其许可，并重新核对实际导出规格（码流等未必等于6000kb）。

## 3. 状态与关键产物

```powershell
python -m actioncut status --project $P
```

| 产物 | 用途 |
|---|---|
| `project.json`, `source_index.json` | 素材清单，路径/时长/画幅/fps/音轨 |
| `analysis/Vxxx/sheet_*.jpg`, `signals.json` | 逐帧证据与客观信号 |
| `events.json` | 全事件标注（人工/AI视觉复核后的唯一语义依据） |
| `brief.json`, `plan/edl.json` | 规则与剪辑决策表（源入出点、成片位置、倍速、理由） |
| `plan/decision_report.md` | 中文逐事件决策报告 |
| `review/index.html`, `preview.mp4`, `review_manifest.json` | 本地检阅页与版本指纹 |
| `approval.json`, `review/decision.json` | 用户审核回执，只对匹配的 EDL+预览 SHA 有效 |
| `plan/jianying_project.json` | 原生剪映草稿位置、段落/构图变换校验记录 |
| `final/…mp4`, `verification.json`, `final_report.md` | 审核批准后的 1080×1920 / 30fps / 6000kb 目标最终物与实测验收 |

## 4. 快速排错

- `ActionCutError: 找不到 ffmpeg/ffprobe`：设 `ACTIONCUT_FFMPEG`/`ACTIONCUT_FFPROBE` 或放 `PATH`。
- `ActionCutError: 找不到剪映专业版...`：设 `JIANYING_INSTALL_ROOT` 到含版本子目录/`videoeditor.dll` 的安装根；`jianying-probe` 查 `codec_dir`。
- `render-preview` filter 语法错误：本实现使用 FFmpeg 9 的 `-filter_complex` 直接传图；旧版也应支持。读 `logs/render_preview.log`。
- 审核按钮无反应：确认页面是从 `http://127.0.0.1:<port>/` 打开且 `serve` 进程仍在；直接打开 HTML 能播放但按钮不能写回报（改在对话里明确回复审核结论）。
- `export-final` 报审核门禁：`status` 查 pending/rejected/stale；`stale` 说明预览/EDL 变了要重审；不能用旧回执。
- 剪映已有同名草稿/运行中：退出剪映、换新 `--name`；不要直接删用户工程。

## 5. 当前仓库的合成演示

`examples/make_demo.py` 能生成一条明确标注 **SYNTHETIC DEMO / 合成演示素材·非实拍** 的36秒动作练习（1280×720、30fps、有声）。`examples/demo/brief.json` 与 `events.json` 是演示用临时要求/标注，**不是真实用户需求**。本次工作区的 `projects\actioncut-demo\run` 是端到端示例；隔离的编码自测副本 `projects\actioncut-encoder-test` 中批准人 `internal-encoder-test` 仅为编码验收，不代表用户审核。真实任务中不得引用这些演示结论。
