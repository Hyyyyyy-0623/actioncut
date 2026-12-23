# ActionCut

**剪映动作精剪 · 可解释、可检阅、可回退的本地剪辑工作流**

> Status: **v0.1.0-beta.2** — early developer preview. Interfaces and project formats may change. The previous `v0.1.0-beta.1` tag stays at the original beta commit.

ActionCut 是一个面向 AI Agent 与本地创作者的剪辑工作流 Skill + CLI：它把素材整理成可复核的动作事件表，按明确规则规划剪辑，再把结果放进本地检视页等待你审核；只有你明确批准当前版本，才允许封装最终成片。

它也提供两种实际落地的协作方式：

- **剪映内剪辑**：用剪映 Editor Agent 粗剪/精剪并原生导出检视代理，再把导出回填到统一的审核界面；
- **本地规则引擎**：事件表 → EDL → FFmpeg 预览/最终封装，以及写入本机剪映草稿继续编辑。

## 这一版能做什么

- **扫描与取证**：递归索引视频，探测时长、画幅、帧率、音轨；生成带时间码的接触表、运动/静音信号和按需的高密度区间细查表。
- **动作规则规划**：区分重要、普通、冗余、语境事件；支持重要动作原速、普通动作按规则提速、删除冗余、目标时长上限/精确目标及不可达说明。
- **本地审核门禁**：`approval.json` 同时绑定 EDL 与预览文件哈希；任一文件变化都会让旧审核失效。审核前不能导出最终成片。
- **联动监视器**：点击原素材事件或成片片段可跳转对应时间；已剪入/已删除事件有不同的原素材/成片对照行为。
- **剪映检视页**：支持剪映原生导出回填、版本号、时长控制、自动重剪需求入口、修改进度（未提交 / 修改中 / 已修改 vN）、全部历史修改意见回顾，以及部分完成 `partial` 状态，避免把未完成的结果冒充全部达成。
- **已提交的全部剪辑要求一页看全**：`python -m actioncut requirements --project <项目目录>` 或检视页「已提交的全部剪辑要求」区块，按提交顺序完整汇总初始文字需求、brief 逐项规则、本版采用的剪辑要求、全部修改意见（含时长自动重剪参数与部分完成结果）与审核退回意见；重复提交原样保留并标注，不遗漏、不截断。
- **分日期多工程总览**：同一天的多段源素材可以组成一个独立单日工程。`multi_review.py` 把多个日期工程的视频、回执取舍、独立审核页入口放进一个可筛选的总览页。
- **最终规格校验**：用户批准后输出 1080×1920 / 9:16 / 30fps / 视频码流目标 6000 kb/s 的 H.264 yuv420p + AAC MP4，并以 `ffprobe` 实测结果为准。
- **可选的本机剪映草稿桥接**：`jianying-build` 可在 Windows 上生成本机剪映草稿并回读校验轨道/时间线；也可通过 Jianying MCP 由剪映自身完成剪辑与导出。

## 仓库结构

```text
SKILL.md                     给 AI Agent 的完整工作流与门禁说明
actioncut/                   Python 包与 CLI
  scan.py / analysis.py      素材索引、取帧、接触表与信号
  planner.py                 brief + events → EDL 与报告
  render.py                  FFmpeg 预览与最终封装
  requirements.py            汇总展示已提交的全部剪辑要求
  review.py / revisions.py   本地审核服务、版本指纹、修改进度
  jianying.py                本机剪映草稿生成与回读
  jianying_review.py         剪映原生导出 → ActionCut 检视页
  multi_review.py            多日期独立工程 → 一页总览
  review*.html               本地审核界面模板
examples/make_demo.py        合成演示素材与完整流水线示例
examples/demo/               演示 brief / events
docs/SCHEMAS.md              数据结构说明
tests/                       单元测试
vendor/jianying-tool/        内置的第三方剪映草稿桥接依赖
scripts/                     Windows 启动脚本
THIRD_PARTY_NOTICES.md       第三方组件与许可说明
```

## 环境要求

- Windows 10/11（若使用本机剪映草稿桥接或桌面需求采集窗口）
- Python 3.10+
- `numpy`、`Pillow`（见 [requirements.txt](requirements.txt)）
- FFmpeg / FFprobe，含 `libx264`、`aac`、`atempo`
- 可选：本机剪映专业版（草稿桥接/剪映 MCP 工作流）；可选文档读取依赖见 [requirements-intake.txt](requirements-intake.txt)

> FFmpeg 不随仓库分发。若 `ffmpeg`/`ffprobe` 不在 PATH，用环境变量 `ACTIONCUT_FFMPEG`、`ACTIONCUT_FFPROBE` 指向可执行文件。

## 快速开始

```powershell
git clone https://github.com/Hyyyyyy-0623/actioncut.git
cd actioncut
python -m pip install -r requirements.txt

# 可选：ffmpeg/ffprobe 在 PATH 时可省略这两行
$env:ACTIONCUT_FFMPEG  = "C:\path\to\ffmpeg.exe"
$env:ACTIONCUT_FFPROBE = "C:\path\to\ffprobe.exe"

python -m actioncut doctor
python -m unittest discover -s tests
```

也可以使用 `scripts\actioncut.ps1 <子命令>` 或 `scripts\actioncut.cmd <子命令>`。

### 典型流程：规则引擎

```powershell
# 1) 采集需求（Tk 窗口；也可在对话里收集后写 intake.json）
python -m actioncut intake --output "<项目目录>\intake.json"

# 2) 索引 / 素材取证
python -m actioncut scan --source "<素材目录>" --project "<项目目录>" --name "<项目名>"
python -m actioncut analyze --project "<项目目录>"

# 3) 审核事件与 brief，规划 EDL
python -m actioncut validate-events --project "<项目目录>" --events "<项目目录>\events.json"
python -m actioncut plan --project "<项目目录>" --brief "<项目目录>\brief.json" --events "<项目目录>\events.json"

# 4) 渲染检视预览并启动本地审核页（仅本机回环地址）
python -m actioncut render-preview --project "<项目目录>"
python -m actioncut serve --project "<项目目录>" --port 8765

# 5) 仅当用户明确批准当前版本后
python -m actioncut export-final --project "<项目目录>"
```

### 典型流程：剪映负责编辑，ActionCut 负责检视

1. 在剪映中（或通过 Jianying MCP 的 Editor Agent）完成粗剪，导出 720P 检视代理；
2. 调用 `actioncut.jianying_review.publish_jianying_review(...)` 把真实导出、时长/段数/取舍回执发布成独立审核页；
3. 提交修改 → 状态 `修改中` → 剪映处理并重新导出 → 下一次发布自动升为 `已修改 vN`；
4. 如有多个日期工程，用 `actioncut.multi_review.publish_dates_gallery(...)` 汇总成多日期总览；
5. 每个版本仍需用户明确审核；未通过不会封装最终成片。

完整 Agent 操作规范见 [SKILL.md](SKILL.md)，数据结构见 [docs/SCHEMAS.md](docs/SCHEMAS.md)。

## 合成演示

仓库不包含任何用户视频或私人项目数据。`examples/make_demo.py` 会生成明确标记为合成演示的测试素材，用来走通扫描、事件表、规划、预览和审核门禁：

```powershell
python examples\make_demo.py --help
```

## 测试

```powershell
python -m unittest discover -s tests
```

```powershell
python -m actioncut requirements --project "<项目目录>"            # 中文清单
python -m actioncut requirements --project "<项目目录>" --json --out "<项目目录>\requirements_all.json"
```

单元测试覆盖事件校验、规划倍速与上限、审核哈希门禁、需求文本/表格读取、修改版本状态机、已提交的全部剪辑要求汇总与展示，以及多日期总览汇总。

## 当前限制（Beta）

- 这是早期 Beta：优先在 Windows 上验证，API/项目文件格式仍可能调整。
- 语义事件标注是“看图判断 + 可编辑清单”，不是全自动黑盒理解；重要边界仍需人工/AI 复核。
- 本机剪映草稿桥接依赖特定版本剪映原生编码组件；剪映更新后可能需要适配。
- 剪映 Agent 的粗剪结果以实际导出与回执为准。ActionCut 会保存并展示“未达到项/部分完成”状态，不会把部分结果标成全部完成。
- 最终规格验收以实际 `ffprobe` 与 `final/verification.json` 为准，预览不等同于最终成片。

## 第三方组件

内置的 open-source 组件及许可信息见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本项目与剪映/CapCut 官方无关联。

## License

MIT — see [LICENSE](LICENSE).
