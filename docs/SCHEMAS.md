# ActionCut 数据契约速查

## `events.json`

`events` 是唯一语义事实来源。`role` 决定默认动作，`importance` 用于优先级与时长不足时的取舍提示，`flags` 是解释性标签。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 唯一 ID，如 `E001` |
| `source_id` | string | `source_index.json` 的 `Vxxx` |
| `start`, `end` | number | 源时间秒；`0 ≤ start < end ≤ duration`，同素材不重叠，全素材建议连续覆盖 |
| `description` | string | 实际看到的事件/动作起止与结果，客观、具体 |
| `role` | enum | `important` 原速保留 / `ordinary` 加速保留 / `redundant` 删除 / `context` 语境素材 |
| `importance` | int 1–5 | 5 核心决定性瞬间，4 重要动作，3 有意义的普通过程，2 弱信息，1 空镜/等待/无信息重复 |
| `flags` | string[] | `key_action`, `peak`, `waiting`, `idle`, `empty_shot`, `repetition`, `reset`, `exit` 等 |
| `focus.x`, `focus.y` | number 0–1 | 竖屏 crop 希望留在画面中的主体中心；默认0.5 |
| `framing` | string? | 可选 `crop` 或 `blur_pad`，覆盖全局取景 |
| `suggested_speed` | number? | 可选；只对允许加速的角色且最终仍受 brief 范围/优先级约束 |
| `confidence` | number 0–1 | 视觉判断置信度；低置信度应停下来抽更多帧核对 |

## `brief.json` 的 `policy`

| role | `action` | 其他键 | 行为 |
|---|---|---|---|
| `important` | `keep`（通常） | `speed:1.0`；特殊慢镜头要 `allow_slow_motion:true` | 原速完整保留，不参与目标时长提速拟合 |
| `ordinary` | `speed` | `speed`, `adjustable`, `min_speed`, `max_speed` | 初始倍速；若总时长超上限，在 `max_speed` 内整体等比提高普通段倍速 |
| `redundant` | `drop` | — | 不进入 EDL，留在 `dropped` 并写理由 |
| `context` | `drop` 或 `keep`/`speed` | 同上 | 默认删除；若需要环境语境可保留 |

顶层：`title`, `theme`, `target_duration`, `target_tolerance`, `target_mode` (`at_most`/`exact`), `allow_drop_ordinary` (默认 false), `speed_range`, `keep_original_audio`, `framing` (`crop`/`blur_pad`), `policy`。

## `plan/edl.json`

- `output`: 固定目标 `{width:1080,height:1920,aspect_ratio:"9:16",fps:30,video_bitrate_kbps:6000,...}`
- `summary`: 事件数、各角色保留数、删除时长、输出时长、事件覆盖率、`target_check`、平均倍速等
- `segments[]`: 每个剪入段：`id`, `event_ids`, `source_id`, `source_rel`, `source_in`, `source_out`, `source_duration`, `speed`, `timeline_in`, `timeline_out`, `timeline_duration`, `role`, `importance`, `description`, `framing{mode,focus_x,focus_y}`, `reason`
- `dropped[]`: `event_id`, `source_id`, `source_in`, `source_out`, `role`, `importance`, `description`, `reason`
- `warnings[]`: 目标不可达/未覆盖等必须告知用户的警告；不埋没

段按素材顺序排序，时间线上 `segments[i+1].timeline_in == segments[i].timeline_out`；同一素材 segment 的 `source_duration == source_out - source_in`。渲染器只读 EDL，不重新猜测事件。

## `review/review_manifest.json` 与 `approval.json`

`review_manifest.json` 记录 `edl_sha256`、`preview_sha256`、`poster_sha256`、`published_at`、预览尺寸时长、`target_output`。  
`approval.json` 由用户明确审核后才写入：`decision=approved|rejected`, `reviewer`, `note`, `decided_at`, `edl_sha256`, `preview_sha256`。

**有效批准条件**：`decision==approved` 且 EDL 当前哈希、预览当前哈希、manifest 三者均一致。重新 plan/render 后旧回执变 stale，不能用于 export。`export-final` 只接受 approved 有效回执。

## `final/verification.json`

ffprobe 实测字段：`format`, `video{codec,profile,width,height,pix_fmt,sample_aspect_ratio,display_aspect_ratio,r_frame_rate,avg_frame_rate,nb_frames,bit_rate_bps,bit_rate_kbps,duration}`, `audio{codec,profile,sample_rate,channels,channel_layout,bit_rate_bps}`, `checks{…ok,actual,required}`, `ok`, `sha256`, `size_bytes`。全部检查通过才写正式验收。
