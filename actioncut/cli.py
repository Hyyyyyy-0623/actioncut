from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .util import ActionCutError, ensure_project, find_ffmpeg, find_ffprobe, read_json, sha256_file, write_json


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _project_arg(args: argparse.Namespace) -> Path:
    return Path(args.project).expanduser().resolve()


def cmd_doctor(args: argparse.Namespace) -> int:
    report: dict[str, Any] = {"actioncut": __version__, "platform": sys.platform, "python": sys.version.split()[0]}
    try:
        ff = find_ffmpeg()
        fp = find_ffprobe()
        report["ffmpeg"] = {"ok": True, "path": str(ff), "ffprobe": str(fp)}
    except ActionCutError as exc:
        report["ffmpeg"] = {"ok": False, "error": str(exc)}
    try:
        from .jianying import probe_jianying

        report["jianying"] = probe_jianying()
    except Exception as exc:
        report["jianying"] = {"ok": False, "error": str(exc)}
    try:
        import PIL
        import numpy

        report["python_modules"] = {"pillow": PIL.__version__, "numpy": numpy.__version__, "ok": True}
    except Exception as exc:
        report["python_modules"] = {"ok": False, "error": str(exc)}
    report["ready"] = bool(report["ffmpeg"].get("ok") and report["jianying"].get("ok") and report["python_modules"].get("ok"))
    _print_json(report)
    return 0 if report["ready"] else 1


def cmd_scan(args: argparse.Namespace) -> int:
    from .scan import create_project

    project_dir = _project_arg(args)
    source = args.source
    name = args.name
    intake_path = project_dir / "intake.json"
    if not source and intake_path.is_file():
        intake = read_json(intake_path)
        source = intake.get("target_folder")
        if not name:
            name = intake.get("title")
        print(f"已从需求采集单读取目标文件夹：{source}")
    if not source:
        raise ActionCutError("缺少目标素材文件夹。请用 --source 指定，或先运行 actioncut intake 打开文件夹选择窗口并把结果保存到 <项目目录>\\intake.json。")
    result = create_project(Path(source), project_dir, name=name, recursive=not args.no_recursive, force=args.force)
    index = result["source_index"]
    print(f"已建立项目：{args.project}")
    print(f"检索到 {index['video_count']} 条视频，总时长 {index['total_duration']:.3f}s")
    for video in index["videos"]:
        print(f"  {video['video_id']}  {video['filename']}  {video['duration']:.2f}s  {video['display_width']}×{video['display_height']}  {video['fps'] or '?'}fps  audio={'yes' if video['has_audio'] else 'no'}")
    if index.get("scan_errors"):
        print(f"有 {len(index['scan_errors'])} 个文件无法探测，详见 source_index.json", file=sys.stderr)
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    from .analysis import analyze_project

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    results = analyze_project(
        project_dir,
        video_ids=args.video_id,
        sample_fps=args.sample_fps,
        motion_fps=args.motion_fps,
        window_seconds=args.window,
        silence_db=args.silence_db,
    )
    for result in results:
        print(
            f"{result['video_id']}  {result['filename']}: {len(result['contact_sheets'])} 张接触表, "
            f"{len(result['activity_windows'])} 个活动窗, 静音 {result['summary']['quiet_seconds']}s"
        )
        for sheet in result["contact_sheets"]:
            print(f"  analysis/{result['video_id']}/{sheet['file']}  [{sheet['start']:.2f}–{sheet['end']:.2f}s]")
    return 0


def cmd_still(args: argparse.Namespace) -> int:
    from .analysis import extract_still

    path = extract_still(_project_arg(args), args.video_id, args.at, Path(args.out))
    print(path)
    return 0


def cmd_inspect_range(args: argparse.Namespace) -> int:
    from .analysis import inspect_range

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    range_meta = inspect_range(
        project_dir,
        args.video_id,
        args.start,
        args.end,
        interval=args.interval,
        cols=args.cols,
        rows=args.rows,
        thumb_width=args.thumb_width,
    )
    print(f"{args.video_id} 细查 {range_meta['start']:.3f}–{range_meta['end']:.3f}s，每 {args.interval:g}s 一帧：")
    for sheet in range_meta["sheets"]:
        print(f"  {sheet['file']}  [{sheet['start']:.3f}–{sheet['end']:.3f}s]")
    return 0


def cmd_validate_events(args: argparse.Namespace) -> int:
    from .planner import coverage_audit, validate_events
    from .scan import load_index

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    events = read_json(Path(args.events))
    normalized = validate_events(events, load_index(project_dir))
    print(f"events.json 校验通过：{len(normalized)} 个事件")
    for role in ("important", "ordinary", "redundant", "context"):
        print(f"  {role}: {sum(1 for e in normalized if e['role'] == role)}")
    coverage = coverage_audit(normalized, load_index(project_dir))
    print(f"  源时间覆盖率：{coverage['coverage_ratio'] * 100:.2f}%")
    for gap in coverage["gaps"][:20]:
        print(f"  ⚠️ 未标注区间 {gap['source_id']} {gap['start']}–{gap['end']}s（请确认是否漏掉事件/等待）")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    from .planner import write_plan

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    brief = read_json(Path(args.brief))
    events = read_json(Path(args.events))
    edl = write_plan(project_dir, brief, events)
    summary = edl["summary"]
    print(f"剪辑方案已生成：{project_dir / 'plan' / 'edl.json'}")
    print(f"输出时长 {summary['output_duration']:.3f}s，剪入 {summary['kept_segments']} 段，删除 {summary['events_removed']} 个事件")
    print(f"  重要动作 {summary['important_kept']} 段，普通动作 {summary['ordinary_kept']} 段，平均倍速 {summary['average_speed_on_kept']:.2f}×")
    print(f"  目标检查：{summary['target_check']}")
    for warning in edl.get("warnings", []):
        print(f"  ⚠️ {warning}", file=sys.stderr)
    print(f"决策报告：{project_dir / 'plan' / 'decision_report.md'}")
    return 0


def cmd_render_preview(args: argparse.Namespace) -> int:
    from .render import render_preview
    from .review import publish_review

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    info = render_preview(project_dir, width=args.width, height=args.height, fps=args.fps, crf=args.crf)
    manifest = publish_review(project_dir, info)
    print(f"检阅预览已生成：{Path(info['path']).resolve()}")
    print(f"检阅页：{project_dir / 'review' / 'index.html'}")
    print(f"预览 SHA-256：{manifest['preview_sha256']}")
    print(f"EDL SHA-256：{manifest['edl_sha256']}")
    print(f"发布时间：{manifest['published_at']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .review import serve_review

    serve_review(_project_arg(args), host=args.host, port=args.port)
    return 0


def _record_cli(args: argparse.Namespace, decision: str) -> int:
    from .review import record_decision

    project_dir = _project_arg(args)
    state = record_decision(project_dir, decision=decision, reviewer=args.reviewer, note=args.note or "")
    print(f"审核结论已记录：{state['status']}（审阅人：{args.reviewer}）")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    return _record_cli(args, "approved")


def cmd_reject(args: argparse.Namespace) -> int:
    return _record_cli(args, "rejected")


def cmd_export_final(args: argparse.Namespace) -> int:
    from .render import render_final
    from .review import approval_state

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    state = approval_state(project_dir)
    if not state.get("effective") or state.get("status") != "approved":
        raise ActionCutError(
            f"审核门禁未放行（当前：{state.get('status')}）。请先在检阅页通过当前版本，或由用户明确批准后运行 approve。"
        )
    edl_path = project_dir / "plan" / "edl.json"
    record = state["record"]
    if not edl_path.is_file() or sha256_file(edl_path) != record.get("edl_sha256"):
        raise ActionCutError("EDL 与已批准版本指纹不一致，拒绝封装。请重新生成预览并复审。")
    output = Path(args.output).expanduser().resolve() if args.output else None
    result = render_final(project_dir, output_path=output)
    print(f"最终成片封装完成并通过校验：{result['file']}")
    print(f"  {result['video']['width']}×{result['video']['height']} · {result['video']['avg_frame_rate']} fps · {result['video']['bit_rate_kbps']} kb/s · {result['duration']:.3f}s")
    print(f"  SHA-256: {result['sha256']}")
    print(f"校验报告：{project_dir / 'final' / 'verification.json'}")
    return 0


def cmd_verify_final(args: argparse.Namespace) -> int:
    from .render import verify_final

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    path = Path(args.file).expanduser().resolve() if args.file else project_dir / "final" / "ActionCut_final_1080x1920_30fps_6000k.mp4"
    expected = None
    if (project_dir / "plan" / "edl.json").is_file():
        expected = float(read_json(project_dir / "plan" / "edl.json")["summary"]["output_duration"])
    result = verify_final(path, expected_duration=expected)
    _print_json(result)
    return 0 if result["ok"] else 1


def cmd_jianying_probe(args: argparse.Namespace) -> int:
    from .jianying import probe_jianying

    project_dir = Path(args.project).expanduser().resolve() if args.project else None
    report = probe_jianying(project_dir)
    _print_json(report)
    return 0 if report.get("ok") else 1


def cmd_jianying_build(args: argparse.Namespace) -> int:
    from .jianying import build_jianying_draft

    project_dir = _project_arg(args)
    ensure_project(project_dir)
    result = build_jianying_draft(
        project_dir,
        name=args.name,
        draft_root=Path(args.draft_root).expanduser().resolve() if args.draft_root else None,
        register=args.register,
        replace=args.replace,
    )
    print(f"剪映工程已生成并回读校验：{result['draft_path']}")
    print(f"  草稿名：{result['draft_name']}；片段：{result['segment_count']} 段；doctor_ok={result['doctor_ok']}")
    if result.get("registration"):
        print(f"  已注册到剪映首页索引；备份：{result['registration']['backup']}")
    print(f"记录：{project_dir / 'plan' / 'jianying_project.json'}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from .review import approval_state

    project_dir = _project_arg(args)
    project = ensure_project(project_dir)
    info: dict[str, Any] = {"project": project, "project_dir": str(project_dir)}
    index_path = project_dir / "source_index.json"
    if index_path.is_file():
        index = read_json(index_path)
        info["source"] = {"videos": len(index.get("videos", [])), "duration": index.get("total_duration", 0)}
        info["analysis"] = {
            v["video_id"]: (project_dir / "analysis" / v["video_id"] / "signals.json").is_file() for v in index.get("videos", [])
        }
    edl_path = project_dir / "plan" / "edl.json"
    if edl_path.is_file():
        edl = read_json(edl_path)
        info["plan"] = {"summary": edl.get("summary"), "warnings": edl.get("warnings"), "edl_sha256": sha256_file(edl_path)}
    manifest_path = project_dir / "review" / "review_manifest.json"
    if manifest_path.is_file():
        manifest = read_json(manifest_path)
        info["review"] = {
            "index_html": str(project_dir / "review" / "index.html"),
            "published_at": manifest.get("published_at"),
            "preview_sha256": manifest.get("preview_sha256"),
        }
    info["approval"] = approval_state(project_dir)
    verification_path = project_dir / "final" / "verification.json"
    if verification_path.is_file():
        verification = read_json(verification_path)
        info["final"] = {"ok": verification.get("ok"), "file": verification.get("file"), "sha256": verification.get("sha256"), "video": verification.get("video")}
    jy_path = project_dir / "plan" / "jianying_project.json"
    if jy_path.is_file():
        jy = read_json(jy_path)
        info["jianying"] = {k: jy.get(k) for k in ("draft_name", "draft_path", "segment_count", "doctor_ok", "registration")}
    _print_json(info)
    return 0


def cmd_intake(args: argparse.Namespace) -> int:
    from .intake import run_intake_gui

    output = Path(args.output).expanduser().resolve()
    result = run_intake_gui(output, initial_folder=args.folder, initial_title=args.title)
    if result:
        print(f"需求采集已保存：{output}")
    else:
        print("未提交需求采集单。")
    return 0


def cmd_read_requirements(args: argparse.Namespace) -> int:
    from .intake import read_requirements_file

    text = read_requirements_file(Path(args.file))
    if args.out:
        Path(args.out).expanduser().resolve().write_text(text, encoding="utf-8")
        print(f"已读取并整理为 UTF-8 文本：{Path(args.out).resolve()}")
    else:
        print(text)
    return 0


def cmd_requirements(args: argparse.Namespace) -> int:
    from .requirements import collect_all_requirements, format_requirements_text

    data = collect_all_requirements(_project_arg(args))
    text = json.dumps(data, ensure_ascii=False, indent=2) if args.json else format_requirements_text(data)
    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(f"已导出全部剪辑要求（{data['total']} 条）：{out_path}")
    else:
        print(text)
    return 0


def cmd_guide_events(args: argparse.Namespace) -> int:
    from .intake import write_action_guide

    project_dir = _project_arg(args)
    result = write_action_guide(project_dir, Path(args.events).expanduser().resolve())
    print("动作区分确认单已生成：")
    print(f"  对话/Markdown：{result['markdown']}")
    print(f"  可编辑表格：{result['csv']}")
    print("请把候选动作表发给用户确认重要 / 普通 / 多余；用户回复后改 events.json，或用 apply-confirmation 合并确认表。")
    return 0


def cmd_apply_confirmation(args: argparse.Namespace) -> int:
    from .intake import apply_action_confirmation

    result = apply_action_confirmation(Path(args.events).expanduser(), Path(args.table).expanduser(), Path(args.out).expanduser())
    print(f"用户动作确认已合并：{result['events']}（修改 {len(result['changes'])} 个事件）")
    for change in result["changes"]:
        print(f"  {change['event_id']}: {change['old_role']} → {change['new_role']}" + (f" · {change['note']}" if change['note'] else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="actioncut", description="ActionCut — 面向剪映的动作精剪工作流：全事件标注、规则取舍、审核门禁、规格封装。")
    parser.add_argument("--version", action="version", version=f"ActionCut {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="检查 FFmpeg、Python 模块与剪映接入环境")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("intake", help="打开剪辑需求采集窗口：选择目标文件夹并填写/导入文本或表格要求")
    p.add_argument("--output", required=True, help="采集结果 JSON，例如 <项目目录>\\intake.json")
    p.add_argument("--folder", help="窗口打开时预填的素材文件夹")
    p.add_argument("--title", help="窗口打开时预填的项目标题")
    p.set_defaults(func=cmd_intake)

    p = sub.add_parser("read-requirements", help="读取 txt/Markdown/CSV/TSV/XLSX 要求表并转换为可读 UTF-8 文本")
    p.add_argument("--file", required=True)
    p.add_argument("--out")
    p.set_defaults(func=cmd_read_requirements)

    p = sub.add_parser("scan", help="递归检索素材文件夹并建立项目（可用 intake.json 中的文件夹）")
    p.add_argument("--source", help="目标文件夹；省略时尝试 <项目目录>\\intake.json 的 target_folder")
    p.add_argument("--project", required=True)
    p.add_argument("--name")
    p.add_argument("--no-recursive", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("analyze", help="生成运动/静音信号和带时间码的逐帧接触表")
    p.add_argument("--project", required=True)
    p.add_argument("--video-id", action="append")
    p.add_argument("--sample-fps", type=float, default=1.0)
    p.add_argument("--motion-fps", type=float, default=4.0)
    p.add_argument("--window", type=float, default=0.5)
    p.add_argument("--silence-db", type=float, default=-45.0)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("still", help="提取某素材某一时刻的高清静帧以核对细节")
    p.add_argument("--project", required=True)
    p.add_argument("--video-id", required=True)
    p.add_argument("--at", type=float, required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_still)

    p = sub.add_parser("inspect-range", help="对指定源时间范围做高密度抽帧接触表（不覆盖粗筛表）")
    p.add_argument("--project", required=True)
    p.add_argument("--video-id", required=True)
    p.add_argument("--start", type=float, required=True)
    p.add_argument("--end", type=float, required=True)
    p.add_argument("--interval", type=float, default=1.0, help="每隔多少秒取一帧；越小越密")
    p.add_argument("--cols", type=int, default=4)
    p.add_argument("--rows", type=int, default=3)
    p.add_argument("--thumb-width", type=int, default=480)
    p.set_defaults(func=cmd_inspect_range)

    p = sub.add_parser("validate-events", help="校验全事件清单 events.json")
    p.add_argument("--project", required=True)
    p.add_argument("--events", required=True)
    p.set_defaults(func=cmd_validate_events)

    p = sub.add_parser("plan", help="根据 brief 与事件清单生成 EDL 和决策报告")
    p.add_argument("--project", required=True)
    p.add_argument("--brief", required=True)
    p.add_argument("--events", required=True)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("guide-events", help="生成动作区分确认单（Markdown + 可编辑 CSV），引导用户确认识别结果")
    p.add_argument("--project", required=True)
    p.add_argument("--events", required=True)
    p.set_defaults(func=cmd_guide_events)

    p = sub.add_parser("apply-confirmation", help="把用户填写的动作确认表合并回 events.json")
    p.add_argument("--events", required=True)
    p.add_argument("--table", required=True, help="由 guide-events 生成的 CSV/XLSX，填写“用户确认”列")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_apply_confirmation)

    p = sub.add_parser("render-preview", help="按 EDL 渲染 9:16 检阅预览并发布本地审核页")
    p.add_argument("--project", required=True)
    p.add_argument("--width", type=int, default=540)
    p.add_argument("--height", type=int, default=960)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--crf", type=int, default=23, help="预览 H.264 CRF；数值越大越快/越小（最终成片不受此值影响）")
    p.set_defaults(func=cmd_render_preview)

    p = sub.add_parser("serve", help="启动仅本机可访问的检阅与审核页面")
    p.add_argument("--project", required=True)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("approve", help="记录用户对当前版本明确的审核通过")
    p.add_argument("--project", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--note")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("reject", help="记录用户对当前版本的退回意见")
    p.add_argument("--project", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--note")
    p.set_defaults(func=cmd_reject)

    p = sub.add_parser("export-final", help="仅在审核通过且版本指纹一致时封装最终成片并校验")
    p.add_argument("--project", required=True)
    p.add_argument("--output")
    p.set_defaults(func=cmd_export_final)

    p = sub.add_parser("verify-final", help="只读复核成片规格")
    p.add_argument("--project", required=True)
    p.add_argument("--file")
    p.set_defaults(func=cmd_verify_final)

    p = sub.add_parser("jianying-probe", help="探测剪映专业版与本机原生编解码组件")
    p.add_argument("--project")
    p.set_defaults(func=cmd_jianying_probe)

    p = sub.add_parser("jianying-build", help="把已审核的 EDL 写成可继续编辑的剪映草稿并回读校验")
    p.add_argument("--project", required=True)
    p.add_argument("--name")
    p.add_argument("--draft-root")
    p.add_argument("--register", action="store_true", help="备份并更新剪映首页草稿索引（剪映需处于关闭状态）")
    p.add_argument("--replace", action="store_true", help="保留参数；为安全当前不会覆盖已有草稿")
    p.set_defaults(func=cmd_jianying_build)

    p = sub.add_parser("status", help="查看项目、分析、审核、剪映与成片状态")
    p.add_argument("--project", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("requirements", help="列出已经提交的所有剪辑要求（初始要求、本版规则、全部修改意见与退回意见）")
    p.add_argument("--project", required=True)
    p.add_argument("--json", action="store_true", help="以 JSON 输出完整结构化清单")
    p.add_argument("--out", help="同时保存清单到文本文件")
    p.set_defaults(func=cmd_requirements)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ActionCutError as exc:
        print(f"ActionCutError: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已停止。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
