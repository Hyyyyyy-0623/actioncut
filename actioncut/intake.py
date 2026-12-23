from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .planner import ROLE_LABELS, validate_events
from .scan import load_index
from .util import ActionCutError, ensure_project, now_iso, read_json, write_json, write_text


def read_requirements_file(path: Path) -> str:
    """Turn a text/CSV/Markdown/Excel requirements file into readable UTF-8 text."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ActionCutError(f"要求文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md", ".markdown", ".json"}:
        try:
            return path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            return path.read_text(encoding="gb18030", errors="replace")
    if suffix in {".docx", ".docm"}:
        try:
            from docx import Document
            from docx.table import Table
            from docx.text.paragraph import Paragraph
            from docx.oxml.ns import qn
        except ModuleNotFoundError as exc:
            raise ActionCutError("读取 Word 要求文档需要 python-docx；可另存为 .txt 或粘贴文字。") from exc
        try:
            document = Document(str(path))
        except Exception as exc:
            raise ActionCutError(f"无法读取 Word 文档（若为旧式 .doc，请另存为 .docx/.pdf/.txt）：{path.name}：{exc}") from exc
        chunks: list[str] = []
        for child in document.element.body.iterchildren():
            if child.tag == qn("w:p"):
                paragraph = Paragraph(child, document)
                text = paragraph.text.strip()
                if not text:
                    continue
                style = (paragraph.style.name if paragraph.style is not None else "") or ""
                low = style.lower()
                if "heading" in low or "标题" in style:
                    import re
                    match = re.search(r"(\d+)", low)
                    level = min(6, int(match.group(1))) if match else 1
                    chunks.append("#" * level + " " + text)
                elif "list" in low or "列表" in style:
                    chunks.append("- " + text)
                else:
                    chunks.append(text)
            elif child.tag == qn("w:tbl"):
                table = Table(child, document)
                rows = [[cell.text.strip().replace("\n", "<br>") for cell in row.cells] for row in table.rows]
                if any(any(c for c in row) for row in rows):
                    chunks.append(_rows_to_markdown(rows, f"{path.name} · 表格{sum(1 for c in chunks if c.startswith('【要求表格')) + 1}"))
        text = "\n\n".join(chunks).strip()
        if not text:
            raise ActionCutError(f"Word 文档中没有可读取的文字：{path.name}")
        return f"【要求文档：{path.name}】\n\n{text}"
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ModuleNotFoundError as exc:
            raise ActionCutError("读取 PDF 要求文档需要 pypdf；请粘贴文字或另存为 .txt。") from exc
        try:
            reader = PdfReader(str(path))
            if getattr(reader, "is_encrypted", False):
                try:
                    unlocked = reader.decrypt("")
                except Exception:
                    unlocked = 0
                if not unlocked:
                    raise ActionCutError(f"PDF 已加密，无法读取：{path.name}。请在提供方解除密码后重新导入。")
            chunks = []
            for number, page in enumerate(reader.pages, start=1):
                extracted = (page.extract_text() or "").strip()
                if extracted:
                    chunks.append(f"【PDF 第 {number} 页】\n{extracted}")
        except ActionCutError:
            raise
        except Exception as exc:
            raise ActionCutError(f"PDF 读取失败：{path.name}：{exc}") from exc
        if not chunks:
            raise ActionCutError(
                f"PDF 中没有可提取的文字层（可能是扫描图片/照片型 PDF）：{path.name}。"
                "请提供可复制文字的 PDF、原始文字/表格，或先把关键内容粘贴到要求框。"
            )
        return f"【要求文档：{path.name}】\n\n" + "\n\n".join(chunks)
    if suffix == ".pptx":
        try:
            from pptx import Presentation
        except ModuleNotFoundError as exc:
            raise ActionCutError("读取演示文稿要求需要 python-pptx；可另存为 PDF/文字后导入。") from exc
        try:
            presentation = Presentation(str(path))
            chunks = []
            for number, slide in enumerate(presentation.slides, start=1):
                parts = []
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False) and getattr(shape, "text", "").strip():
                        parts.append(shape.text.strip())
                    if getattr(shape, "has_table", False):
                        rows = [[cell.text.strip().replace("\n", "<br>") for cell in row.cells] for row in shape.table.rows]
                        if rows:
                            parts.append(_rows_to_markdown(rows, f"幻灯片{number}表格"))
                if parts:
                    chunks.append(f"【幻灯片 {number}】\n" + "\n\n".join(parts))
        except Exception as exc:
            raise ActionCutError(f"演示文稿读取失败：{path.name}：{exc}") from exc
        if not chunks:
            raise ActionCutError(f"演示文稿中没有可读取的文字：{path.name}")
        return f"【要求文档：{path.name}】\n\n" + "\n\n".join(chunks)
    if suffix in {".csv", ".tsv"}:
        raw = None
        for enc in ("utf-8-sig", "gb18030"):
            try:
                raw = path.read_text(encoding=enc)
                break
            except UnicodeDecodeError:
                continue
        if raw is None:
            raise ActionCutError(f"无法识别表格文件编码：{path}")
        delimiter = "\t" if suffix == ".tsv" else ","
        rows = [row for row in csv.reader(raw.splitlines(), delimiter=delimiter) if any(str(c).strip() for c in row)]
        return _rows_to_markdown(rows, path.name)
    if suffix in {".xlsx", ".xlsm"}:
        try:
            import openpyxl
        except ModuleNotFoundError as exc:
            raise ActionCutError("读取 Excel 要求表需要 openpyxl；可另存为 CSV 或 .txt 后导入。") from exc
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        chunks: list[str] = []
        try:
            for ws in wb.worksheets:
                rows = []
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    if i >= 500:
                        rows.append(["…", "仅读取前500行"])
                        break
                    vals = ["" if v is None else str(v).strip() for v in row[:40]]
                    if any(vals):
                        rows.append(vals)
                if rows:
                    chunks.append(f"【工作表：{ws.title}】\n" + _rows_to_markdown(rows, path.name))
        finally:
            wb.close()
        return "\n\n".join(chunks)
    if suffix == ".xls":
        raise ActionCutError("旧式 .xls 不能直接读取；请另存为 .xlsx/.csv 或把表格内容粘贴到要求框。")
    raise ActionCutError(
        f"暂不支持这种要求文件：{suffix or '(无扩展名)'}。"
        "窗口现支持文本/Markdown/JSON、Word(.docx)、PDF(有文字层)、Excel(.xlsx/.xlsm)、CSV/TSV、PowerPoint(.pptx)。"
        "旧式二进制 .doc/.xls 请先另存为 .docx/.xlsx 或 PDF；扫描图片型 PDF 请先 OCR 或粘贴文字。"
    )


def _rows_to_markdown(rows: list[list[Any]], title: str) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    normalized = [[str(cell or "").replace("|", "\\|").replace("\n", "<br>") for cell in row] + [""] * (width - len(row)) for row in rows]
    lines = [f"【要求表格：{title}】", "", "| " + " | ".join(normalized[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in normalized[1:]]
    return "\n".join(lines)


def run_intake_gui(output_path: Path, *, initial_folder: str | None = None, initial_title: str | None = None) -> dict[str, Any]:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, scrolledtext, ttk
    except Exception as exc:
        raise ActionCutError("当前 Python 没有可用的 Tkinter 图形窗口；请直接在对话中回复目标文件夹和要求文本/表格。") from exc

    output_path = Path(output_path).expanduser().resolve()
    imported: list[str] = []
    root = tk.Tk()
    root.title("ActionCut · 剪辑需求采集")
    root.geometry("920x830")
    root.minsize(760, 680)
    bg = "#0b1523"
    panel = "#122238"
    fg = "#eaf3fb"
    muted = "#9fb3c8"
    accent = "#38d9e6"
    orange = "#ffbc5c"
    root.configure(bg=bg)
    try:
        root.tk.call("tk", "scaling", 1.15)
    except Exception:
        pass
    font = ("Microsoft YaHei UI", 10)
    font_small = ("Microsoft YaHei UI", 9)
    font_bold = ("Microsoft YaHei UI", 10, "bold")
    font_title = ("Microsoft YaHei UI", 20, "bold")

    header = tk.Frame(root, bg=bg)
    header.pack(fill="x", padx=28, pady=(22, 10))
    tk.Label(header, text="ACTIONCUT", font=("Segoe UI", 11, "bold"), fg=accent, bg=bg).pack(anchor="w")
    tk.Label(header, text="先把素材和你的剪辑要求告诉我", font=font_title, fg=fg, bg=bg).pack(anchor="w", pady=(3, 5))
    tk.Label(header, text="支持粘贴文字，或导入 Word / PDF / Excel / CSV / PPT 等要求文档与表格；看到素材事件候选后我再引导你区分重要 / 普通 / 多余动作。", font=font_small, fg=muted, bg=bg).pack(anchor="w")

    form = tk.Frame(root, bg=panel)
    form.pack(fill="both", expand=True, padx=28, pady=(4, 16))
    form.grid_columnconfigure(0, weight=1)
    form.grid_columnconfigure(1, weight=0)

    def label(row: int, text: str) -> None:
        tk.Label(form, text=text, font=font_bold, fg=fg, bg=panel).grid(row=row, column=0, sticky="w", padx=20, pady=(16 if row == 0 else 10, 5))

    label(0, "① 目标素材文件夹（必填，可递归含子文件夹）")
    frow = tk.Frame(form, bg=panel)
    frow.grid(row=1, column=0, columnspan=2, sticky="ew", padx=20)
    folder_var = tk.StringVar(value=initial_folder or "")
    folder_entry = tk.Entry(frow, textvariable=folder_var, font=font, bg="#07111e", fg=fg, insertbackground=fg, relief="flat")
    folder_entry.pack(side="left", fill="x", expand=True, ipady=7)

    def browse() -> None:
        initial = folder_var.get().strip() or None
        chosen = filedialog.askdirectory(parent=root, title="选择存放视频素材的文件夹", initialdir=initial if initial and Path(initial).is_dir() else None, mustexist=True)
        if chosen:
            folder_var.set(chosen)

    tk.Button(frow, text="浏览文件夹…", command=browse, font=font, bg="#1c3d55", fg=fg, activebackground="#285673", activeforeground=fg, relief="flat", padx=12, pady=6).pack(side="left", padx=(10, 0))

    label(2, "② 项目 / 成片标题（用于检阅页与剪映草稿命名）")
    title_var = tk.StringVar(value=initial_title or "")
    tk.Entry(form, textvariable=title_var, font=font, bg="#07111e", fg=fg, insertbackground=fg, relief="flat").grid(row=3, column=0, columnspan=2, sticky="ew", padx=20, ipady=7)

    rhead = tk.Frame(form, bg=panel)
    rhead.grid(row=4, column=0, columnspan=2, sticky="ew", padx=20, pady=(16, 5))
    tk.Label(rhead, text="③ 你的要求（可直接写；或导入 Word/PDF/Excel/CSV/PPT/文本）", font=font_bold, fg=fg, bg=panel).pack(side="left")

    def import_file() -> None:
        file = filedialog.askopenfilename(parent=root, title="导入文本、文档或表格要求", filetypes=[
            ("支持的文档与表格", "*.txt *.md *.markdown *.json *.docx *.pdf *.xlsx *.xlsm *.csv *.tsv *.pptx"),
            ("Word 文档", "*.docx *.docm"),
            ("PDF 文档", "*.pdf"),
            ("Excel / CSV 表格", "*.xlsx *.xlsm *.csv *.tsv"),
            ("PowerPoint", "*.pptx"),
            ("文本 / Markdown", "*.txt *.md *.markdown *.json"),
            ("所有文件", "*.*"),
        ])
        if not file:
            return
        try:
            content = read_requirements_file(Path(file))
        except ActionCutError as exc:
            messagebox.showwarning("无法读取该文件", str(exc), parent=root)
            return
        imported.append(str(Path(file).resolve()))
        req.insert("end", f"\n\n【已导入文件：{Path(file).name}】\n{content}\n")
        req.see("end")

    tk.Button(rhead, text="导入要求文件…", command=import_file, font=font_small, bg="#284358", fg=fg, activebackground="#365b76", activeforeground=fg, relief="flat", padx=10, pady=4).pack(side="right")
    req = scrolledtext.ScrolledText(form, height=13, wrap="word", font=font, bg="#07111e", fg=fg, insertbackground=fg, relief="flat", padx=12, pady=10)
    req.grid(row=5, column=0, columnspan=2, sticky="nsew", padx=20)
    template = (
        "【请在冒号后填写；不确定的可以留空或写“由你建议”】\n"
        "成片主题 / 用途：\n"
        "目标时长或时长上限：\n"
        "必须保留的重要动作 / 信息：\n"
        "普通动作与可接受倍速：\n"
        "可以删除的多余动作：\n"
        "原声 / 字幕 / 音乐：\n"
        "竖屏取景偏好 / 其他：\n"
    )
    req.insert("1.0", template)
    form.grid_rowconfigure(5, weight=1)

    guide_var = tk.BooleanVar(value=True)
    guide_check = tk.Checkbutton(
        form,
        text="④ 动作区分：先看素材里的事件候选，再由 ActionCut 引导我确认哪些是重要 / 普通 / 多余（推荐）",
        variable=guide_var,
        font=font,
        fg=fg,
        bg=panel,
        selectcolor="#07111e",
        activebackground=panel,
        activeforeground=fg,
        highlightthickness=0,
        wraplength=820,
        justify="left",
    )
    guide_check.grid(row=6, column=0, columnspan=2, sticky="w", padx=20, pady=(14, 4))
    tk.Label(form, text="可选：动作区分初稿（动作类型 / 识别线索 / 期望处理或倍速 / 例外）", font=font_small, fg=muted, bg=panel).grid(row=7, column=0, columnspan=2, sticky="w", padx=20, pady=(4, 4))
    action_notes = tk.Text(form, height=4, wrap="word", font=font, bg="#07111e", fg=fg, insertbackground=fg, relief="flat", padx=10, pady=8)
    action_notes.grid(row=8, column=0, columnspan=2, sticky="ew", padx=20)

    footer = tk.Frame(form, bg=panel)
    footer.grid(row=9, column=0, columnspan=2, sticky="ew", padx=20, pady=(14, 18))
    status = tk.Label(footer, text="仅在本机写入采集结果；不上传素材或要求。提交后请回到对话告知已提交。", font=font_small, fg=muted, bg=panel)
    status.pack(side="left")

    def meaningful_requirements(text: str) -> bool:
        heading_prefixes = ("成片主题", "目标时长", "必须保留", "普通动作", "可以删除", "原声", "竖屏取景")
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("【"):
                continue
            if any(line.startswith(x) for x in heading_prefixes):
                if "：" in line and line.split("：", 1)[1].strip():
                    return True
                continue
            if len(line) >= 2:
                return True
        return False

    def submit() -> None:
        folder = folder_var.get().strip().strip('"')
        if not folder:
            messagebox.showwarning("还缺目标文件夹", "请填写或点击“浏览文件夹”选择视频素材文件夹。", parent=root)
            return
        if not Path(folder).is_dir():
            messagebox.showwarning("文件夹不可用", f"找不到这个文件夹：\n{folder}", parent=root)
            return
        text = req.get("1.0", "end").strip()
        if not meaningful_requirements(text):
            messagebox.showwarning("还缺剪辑要求", "请至少填写一段具体要求，或点击“导入要求文件”导入文本/表格。若暂时没有细节，可写“先按你的建议出检阅版，时长不限”。", parent=root)
            return
        notes = action_notes.get("1.0", "end").strip()
        data = {
            "schema_version": 1,
            "submitted_at": now_iso(),
            "target_folder": str(Path(folder).resolve()),
            "title": title_var.get().strip() or Path(folder).name,
            "requirements_text": text,
            "imported_requirement_files": imported,
            "guide_actions_after_analysis": bool(guide_var.get()),
            "action_differentiation_notes": notes,
            "source": "ActionCut intake window",
        }
        try:
            write_json(output_path, data)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=root)
            return
        print(f"INTAKE_SAVED: {output_path}", flush=True)
        messagebox.showinfo("已收到", "素材文件夹和剪辑要求已在本机保存。\n请回到对话，告知 ActionCut 已提交。", parent=root)
        root.destroy()

    tk.Button(footer, text="提交给 ActionCut", command=submit, font=font_bold, bg=accent, fg="#041019", activebackground="#73edf3", activeforeground="#041019", relief="flat", padx=20, pady=8).pack(side="right")
    tk.Button(footer, text="关闭", command=root.destroy, font=font, bg="#263d54", fg=fg, activebackground="#35536e", activeforeground=fg, relief="flat", padx=15, pady=8).pack(side="right", padx=(0, 10))
    root.bind("<Escape>", lambda _event: root.destroy())
    # Closing the window without submitting writes nothing.
    root.mainloop()
    return read_json(output_path) if output_path.is_file() else {}


def write_action_guide(project_dir: Path, events_path: Path) -> dict[str, str]:
    """Create a human-confirmable action-role table for guided differentiation."""
    project_dir = Path(project_dir).resolve()
    ensure_project(project_dir)
    index = load_index(project_dir)
    raw = read_json(Path(events_path))
    events = validate_events(raw, index)
    videos = {v["video_id"]: v for v in index["videos"]}
    plan_dir = project_dir / "plan"
    rows: list[list[str]] = []
    md = [
        "# 动作区分确认单",
        "",
        "请先看下面的候选事件与 AI 的初步判断，再告诉 ActionCut 哪些判断要改。",
        "可直接回复文字，例如：“E003 和 E006 重要；E002/E009 普通，最多 1.5×；E007 删除；其余同意。”",
        "也可以用 Excel 打开同目录的 CSV，在“用户确认”列填 `重要` / `普通` / `多余` / `删除` / `保留原速` / `同意`，保存后告诉 Agent 文件名。",
        "",
        "| 事件 | 素材与源时间 | 画面中发生的动作/事件 | 初步判断 | 重要度 | 动作类型 | 建议倍速/处理 | 待确认删减或备注 | 用户确认（留空=同意初步判断） |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    headers = ["事件ID", "素材", "源起点s", "源终点s", "初步判断", "重要度", "动作类型", "建议倍速", "建议处理", "动作描述", "建议删减或待确认", "用户确认（留空=同意）", "用户备注"]
    for e in sorted(events, key=lambda x: (x["source_id"], x["start"])):
        role = e["role"]
        category = str(e.get("category") or e.get("action_type") or ROLE_LABELS[role])
        hint = e.get("suggested_speed")
        speed_text = f"{float(hint):g}×" if hint is not None else "按 brief"
        if role == "redundant" or role == "context":
            action = "删除" if role == "redundant" else "待确认保留或删除"
            speed_text = "—"
        elif role == "important":
            action = f"保留完整 {speed_text if hint is not None else '1×'}"
        else:
            action = f"保留并加速 {speed_text}"
        note_parts = []
        if e.get("decision_note") or e.get("confirmation_note"):
            note_parts.append(str(e.get("decision_note") or e.get("confirmation_note")))
        if isinstance(e.get("needs_review"), list) and e["needs_review"]:
            note_parts.append("待复核：" + "；".join(str(x) for x in e["needs_review"]))
        note = " | ".join(note_parts).replace("|", "\\|").replace("\n", " ")
        desc = e["description"].replace("|", "\\|").replace("\n", " ")
        md.append(
            f"| {e['id']} | {e['source_id']} `{videos[e['source_id']]['filename']}` · {e['start']:.3f}–{e['end']:.3f}s | {desc} | {ROLE_LABELS[role]} | {e['importance']} | {category} | {action} | {note} |  |"
        )
        rows.append([e["id"], f"{e['source_id']} {videos[e['source_id']]['filename']}", f"{e['start']:.3f}", f"{e['end']:.3f}", ROLE_LABELS[role], str(e["importance"]), category, speed_text, action, e["description"], note, "", ""])
    md += [
        "",
        "还需确认的规则：",
        "- 普通动作初始倍速与最高倍速？",
        "- 目标时长是硬性上限、精确时长，还是不限制？",
        "- 原声是否保留？竖屏已为 9:16；需要居中裁切、跟随某个主体，还是整幅模糊衬底？",
        "",
    ]
    md_path = plan_dir / "action_confirmation.md"
    csv_path = plan_dir / "action_confirmation.csv"
    write_text(md_path, "\n".join(md))
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)
    return {"markdown": str(md_path), "csv": str(csv_path)}


def apply_action_confirmation(events_path: Path, table_path: Path, out_path: Path) -> dict[str, Any]:
    """Merge a filled confirmation CSV back into events.json."""
    raw = read_json(Path(events_path))
    entries = raw.get("events") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ActionCutError("events 文件顶层应为列表或含 events 的对象。")
    by_id = {str(e.get("id")): e for e in entries if isinstance(e, dict)}
    table_path = Path(table_path).expanduser().resolve()
    rows: list[list[str]] = []
    if table_path.suffix.lower() == ".csv":
        try:
            text = table_path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = table_path.read_text(encoding="gb18030")
        rows = list(csv.reader(text.splitlines()))
    elif table_path.suffix.lower() in {".xlsx", ".xlsm"}:
        try:
            import openpyxl
        except ModuleNotFoundError as exc:
            raise ActionCutError("读取 Excel 确认表需要 openpyxl。") from exc
        wb = openpyxl.load_workbook(table_path, read_only=True, data_only=True)
        try:
            ws = wb.worksheets[0]
            rows = [["" if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    else:
        raise ActionCutError("动作确认表只支持 .csv 或 .xlsx。")
    if not rows:
        raise ActionCutError("确认表为空。")
    headers = [str(x).strip() for x in rows[0]]
    try:
        id_col = next(i for i, h in enumerate(headers) if "事件" in h or h.lower() in {"id", "event id", "event_id"})
        confirm_col = next(i for i, h in enumerate(headers) if "用户确认" in h or h.strip() in {"确认", "我的确认", "你的确认"})
    except StopIteration as exc:
        raise ActionCutError("确认表需要包含“事件ID”和“用户确认”列（由 guide-events 生成的模板即可）。") from exc
    note_col = next((i for i, h in enumerate(headers) if "备注" in h or "意见" in h), None)
    changes: list[dict[str, Any]] = []
    unknown: list[str] = []
    mapping = {
        "重要": "important", "重要动作": "important", "原速": "important", "原速保留": "important", "保留原速": "important",
        "普通": "ordinary", "普通动作": "ordinary", "加速": "ordinary",
        "多余": "redundant", "多余动作": "redundant", "删除": "redundant", "删": "redundant",
        "语境": "context", "语境素材": "context",
    }
    for row in rows[1:]:
        if id_col >= len(row):
            continue
        eid = str(row[id_col]).strip()
        if not eid:
            continue
        if eid not in by_id:
            unknown.append(eid)
            continue
        value = str(row[confirm_col]).strip() if confirm_col < len(row) else ""
        if not value or value in {"同意", "OK", "ok", "通过", "保持", "保持原判", "无异议"}:
            continue
        role = mapping.get(value)
        if role is None:
            raise ActionCutError(f"{eid}: 用户确认值 {value!r} 无法识别；请使用 重要/普通/多余/删除/保留原速/同意。")
        entry = by_id[eid]
        old_role = entry.get("role")
        entry["role"] = role
        importance = int(entry.get("importance", 3))
        if role == "important":
            entry["importance"] = max(4, importance)
        elif role == "ordinary":
            entry["importance"] = 3 if importance >= 4 or importance <= 1 else importance
        elif role == "redundant":
            entry["importance"] = min(2, importance)
        entry["role_source"] = "user_confirmed"
        note = str(row[note_col]).strip() if note_col is not None and note_col < len(row) else ""
        if note:
            entry["user_note"] = note
        changes.append({"event_id": eid, "old_role": old_role, "new_role": role, "note": note})
    if unknown:
        raise ActionCutError("确认表含未知事件：" + ", ".join(unknown[:20]))
    result = raw if isinstance(raw, dict) else {"events": raw}
    result["events"] = entries
    result["action_confirmation_applied_at"] = now_iso()
    write_json(Path(out_path), result)
    return {"events": str(Path(out_path)), "changes": changes}
