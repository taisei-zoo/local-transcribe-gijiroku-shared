# user_submit_gui.py
# -*- coding: utf-8 -*-
"""
職員側の依頼登録用GUI。

役割:
- 会議名、ファイル、固有名詞、生成タイプ、AIへの指示を登録
- 共有フォルダーの「文字起こし依頼\会議名_日時」へファイルをコピー
- 最後に _UPLOAD_DONE.txt を作成

注意:
- このEXEではWhisper/LM Studio処理は行わない。
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    from prompts import GenType, template_for_label
except Exception:
    GenType = None  # type: ignore

    def template_for_label(label: str) -> str:  # type: ignore
        return "以下の入力テキストを要約してください。入力にない事実は推測しないでください。"


DEFAULT_CONFIG = {
    "base_dir": r"\\共有\文字起こし",
    "user_default_gen_type": "要点要約（長）",
    # 空または未指定の場合は、EXE/py と同じ階層の「固有名詞テンプレート」を見る
    "terms_template_dir": "固有名詞テンプレート",
}

GEN_TYPE_LABELS = ["要点要約（長）", "議事録", "汎用要約（自由指示）"]


def script_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def load_config() -> dict:
    cfg = DEFAULT_CONFIG.copy()
    p = script_dir() / "config.json"
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8-sig")))
        except Exception:
            pass
    return cfg


def resolve_config_path(value: str | None, default_relative: str) -> Path:
    """config内のパスを解決する。空ならbat/exeと同階層のdefault_relativeを使う。"""
    raw = (value or "").strip()
    if not raw:
        return script_dir() / default_relative
    p = Path(raw)
    if p.is_absolute() or raw.startswith("\\"):
        return p
    return script_dir() / p


def safe_folder_name(name: str) -> str:
    for ch in ['\\', '/', ':', '*', '?', '"', '<', '>', '|']:
        name = name.replace(ch, '_')
    return name.strip() or "文字起こし依頼"


def unique_dir(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        cand = path.parent / f"{path.name}_{i}"
        if not cand.exists():
            return cand
        i += 1


class SubmitApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.config = load_config()
        self.files: list[Path] = []
        self.template_dir = resolve_config_path(str(self.config.get("terms_template_dir", "")), "固有名詞テンプレート")
        self.template_items: dict[str, Path] = {}
        self.terms_template_var = tk.StringVar()
        self.root.title("ローカル文字起こし・要約 依頼登録")
        # 画面が小さい端末でも「依頼を登録」ボタンに必ず触れるよう、
        # 入力フォーム部分だけをスクロール領域にし、下部ボタンは固定表示する。
        self.root.geometry("1050x780")
        self.root.minsize(820, 560)

        self.meeting_var = tk.StringVar()
        self.gen_type_var = tk.StringVar(value=str(self.config.get("user_default_gen_type", "要点要約（長）")))

        self.build_ui()
        self.refresh_terms_templates(show_error=False)
        self.on_gen_type_change()

    def _create_scrollable_area(self) -> tk.Frame:
        """フォーム全体を縦スクロール可能にする。

        プロンプト欄など個別にスクロールするTextはそのまま使えるが、
        画面全体にもスクロールバーを付け、下部の登録ボタンは固定表示する。
        """
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(0, weight=1)

        outer = tk.Frame(self.root)
        outer.grid(row=0, column=0, sticky="nsew")
        outer.grid_rowconfigure(0, weight=1)
        outer.grid_columnconfigure(0, weight=1)

        canvas = tk.Canvas(outer, highlightthickness=0)
        scrollbar = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        content = tk.Frame(canvas)
        window_id = canvas.create_window((0, 0), window=content, anchor="nw")

        def _on_content_configure(event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event):
            # Canvas幅に中身を合わせる。横スクロールを避けるため。
            canvas.itemconfigure(window_id, width=event.width)

        content.bind("<Configure>", _on_content_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        def _wheel(event):
            # Windows: event.delta は 120 単位。
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        # Text/Comboboxなどの個別ウィジェット操作を邪魔しすぎないよう、
        # フォーム領域にマウスが入っている間だけ全体スクロールを有効化する。
        def _bind_mousewheel(event=None):
            canvas.bind_all("<MouseWheel>", _wheel)

        def _unbind_mousewheel(event=None):
            canvas.unbind_all("<MouseWheel>")

        outer.bind("<Enter>", _bind_mousewheel)
        outer.bind("<Leave>", _unbind_mousewheel)

        self._scroll_canvas = canvas
        return content

    def build_ui(self) -> None:
        main = self._create_scrollable_area()

        top = tk.Frame(main)
        top.pack(fill="x", padx=10, pady=8)

        tk.Label(top, text="会議名・案件名：").grid(row=0, column=0, sticky="w")
        tk.Entry(top, textvariable=self.meeting_var, width=70).grid(row=0, column=1, sticky="we", padx=4)
        top.grid_columnconfigure(1, weight=1)

        tk.Label(top, text="生成タイプ：").grid(row=1, column=0, sticky="w", pady=(8, 0))
        type_frame = tk.Frame(top)
        type_frame.grid(row=1, column=1, sticky="w", pady=(8, 0))
        for label in GEN_TYPE_LABELS:
            tk.Radiobutton(type_frame, text=label, variable=self.gen_type_var, value=label, command=self.on_gen_type_change).pack(side="left", padx=(0, 16))

        file_frame = tk.LabelFrame(main, text="登録するファイル（音声 / txt / Word / Excel / PDF）", padx=8, pady=8)
        file_frame.pack(fill="both", padx=10, pady=6)
        btns = tk.Frame(file_frame)
        btns.pack(fill="x")
        tk.Button(btns, text="ファイル追加", command=self.add_files).pack(side="left")
        tk.Button(btns, text="選択削除", command=self.remove_selected).pack(side="left", padx=6)
        tk.Button(btns, text="全削除", command=self.clear_files).pack(side="left")
        self.file_list = tk.Listbox(file_frame, height=8)
        self.file_list.pack(fill="both", expand=True, pady=(6, 0))

        terms_frame = tk.LabelFrame(main, text="固有名詞（任意・1行1語）", padx=8, pady=8)
        terms_frame.pack(fill="both", padx=10, pady=6)
        terms_buttons = tk.Frame(terms_frame)
        terms_buttons.pack(fill="x", pady=(0, 6))
        tk.Button(terms_buttons, text="固有名詞取込", command=self.import_terms).pack(side="left")
        tk.Button(terms_buttons, text="固有名詞出力", command=self.export_terms).pack(side="left", padx=6)
        tk.Button(terms_buttons, text="クリア", command=self.clear_terms).pack(side="left")
        tk.Label(terms_buttons, text="※1行1語のtxtを取り込めます。出力すると他の会議で再利用できます。", fg="gray").pack(side="left", padx=8)

        template_frame = tk.Frame(terms_frame)
        template_frame.pack(fill="x", pady=(0, 6))
        tk.Label(template_frame, text="テンプレート：").pack(side="left")
        self.terms_template_combo = ttk.Combobox(template_frame, textvariable=self.terms_template_var, state="readonly", width=38)
        self.terms_template_combo.pack(side="left", padx=(4, 6))
        tk.Button(template_frame, text="テンプレート取込", command=self.import_selected_terms_template).pack(side="left")
        tk.Button(template_frame, text="再読込", command=lambda: self.refresh_terms_templates(show_error=True)).pack(side="left", padx=6)
        tk.Button(template_frame, text="フォルダーを開く", command=self.open_terms_template_dir).pack(side="left")
        self.template_status_var = tk.StringVar(value=f"テンプレート置き場: {self.template_dir}")
        tk.Label(template_frame, textvariable=self.template_status_var, fg="gray").pack(side="left", padx=8)

        self.terms_text = tk.Text(terms_frame, height=5, font=("Meiryo", 10))
        self.terms_text.pack(fill="both", expand=True)

        prompt_frame = tk.LabelFrame(main, text="AIへの指示（必要に応じて編集可）", padx=8, pady=8)
        prompt_frame.pack(fill="both", expand=True, padx=10, pady=6)
        prompt_buttons = tk.Frame(prompt_frame)
        prompt_buttons.pack(fill="x")
        tk.Button(prompt_buttons, text="標準テンプレートに戻す", command=self.reset_prompt).pack(side="left")
        tk.Label(prompt_buttons, text="※気にしない場合はそのまま登録。汎用要約では自由に書き換えてください。", fg="gray").pack(side="left", padx=8)
        self.prompt_text = tk.Text(prompt_frame, height=14, font=("Meiryo", 10), wrap="word")
        self.prompt_text.pack(fill="both", expand=True, pady=(6, 0))

        bottom = tk.Frame(self.root, bd=1, relief="raised")
        bottom.grid(row=1, column=0, sticky="ew")
        bottom.grid_columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(value=f"共有ルート: {self.config.get('base_dir')}")
        tk.Label(bottom, textvariable=self.status_var, fg="gray", anchor="w").grid(row=0, column=0, sticky="ew", padx=10, pady=8)
        tk.Button(bottom, text="依頼を登録", command=self.submit, width=18).grid(row=0, column=1, sticky="e", padx=10, pady=8)

    def on_gen_type_change(self) -> None:
        self.reset_prompt()

    def reset_prompt(self) -> None:
        label = self.gen_type_var.get()
        self.prompt_text.delete("1.0", tk.END)
        self.prompt_text.insert("1.0", template_for_label(label))

    def add_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="登録するファイルを選択",
            filetypes=[
                ("対応ファイル", "*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.mp4 *.webm *.txt *.md *.docx *.xlsx *.pdf"),
                ("すべてのファイル", "*.*"),
            ],
        )
        for p in paths:
            path = Path(p)
            if path not in self.files:
                self.files.append(path)
                self.file_list.insert(tk.END, str(path))

    def remove_selected(self) -> None:
        selected = list(self.file_list.curselection())
        for idx in reversed(selected):
            self.file_list.delete(idx)
            del self.files[idx]

    def clear_files(self) -> None:
        self.file_list.delete(0, tk.END)
        self.files.clear()

    def refresh_terms_templates(self, show_error: bool = False) -> None:
        """configで指定されたテンプレート置き場から .txt を読み、プルダウンへ反映する。"""
        self.template_items.clear()
        try:
            if not self.template_dir.exists():
                self.terms_template_combo.configure(values=[])
                self.terms_template_var.set("")
                self.template_status_var.set(f"テンプレート置き場なし: {self.template_dir}")
                if show_error:
                    messagebox.showwarning("テンプレート", f"テンプレート置き場が見つかりません。\n\n{self.template_dir}")
                return

            files = sorted(self.template_dir.glob("*.txt"), key=lambda x: x.name.lower())
            for f in files:
                # 表示名は拡張子なし。重複時はファイル名で区別する。
                name = f.stem
                display = name if name not in self.template_items else f.name
                self.template_items[display] = f

            values = list(self.template_items.keys())
            self.terms_template_combo.configure(values=values)
            if values:
                if self.terms_template_var.get() not in values:
                    self.terms_template_var.set(values[0])
                self.template_status_var.set(f"テンプレート: {len(values)}件 / {self.template_dir}")
            else:
                self.terms_template_var.set("")
                self.template_status_var.set(f"テンプレートなし: {self.template_dir}")
        except Exception as e:
            self.terms_template_combo.configure(values=[])
            self.terms_template_var.set("")
            self.template_status_var.set(f"テンプレート読込エラー: {self.template_dir}")
            if show_error:
                messagebox.showerror("エラー", f"テンプレート一覧の読み込みに失敗しました。\n\n{self.template_dir}\n\n{e}")

    def _merge_terms_from_text(self, text: str) -> tuple[int, int]:
        """テキストを1行1語として固有名詞欄に重複なしで追加する。Returns: (追加数, 重複数)"""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        current_lines = [line.strip() for line in self.terms_text.get("1.0", tk.END).splitlines() if line.strip()]
        existing = set(current_lines)
        added: list[str] = []
        skipped = 0
        for line in lines:
            if line in existing:
                skipped += 1
                continue
            added.append(line)
            existing.add(line)
        merged = current_lines + added
        self.terms_text.delete("1.0", tk.END)
        self.terms_text.insert("1.0", "\n".join(merged))
        if merged:
            self.terms_text.insert(tk.END, "\n")
        return len(added), skipped

    def import_selected_terms_template(self) -> None:
        name = self.terms_template_var.get().strip()
        if not name:
            messagebox.showinfo("テンプレート", "取り込むテンプレートが選択されていません。")
            return
        path = self.template_items.get(name)
        if not path:
            messagebox.showwarning("テンプレート", "選択されたテンプレートが見つかりません。再読込してください。")
            return
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            added, skipped = self._merge_terms_from_text(text)
            messagebox.showinfo("テンプレート取込完了", f"{path.name} から {added}件を追加しました。\n重複スキップ: {skipped}件")
        except Exception as e:
            messagebox.showerror("エラー", f"テンプレートの取り込みに失敗しました。\n\n{path}\n\n{e}")

    def open_terms_template_dir(self) -> None:
        try:
            self.template_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(self.template_dir))  # type: ignore[attr-defined]
        except Exception as e:
            messagebox.showerror("エラー", f"テンプレート置き場を開けませんでした。\n\n{self.template_dir}\n\n{e}")

    def import_terms(self) -> None:
        path = filedialog.askopenfilename(
            title="固有名詞ファイルを取り込む",
            filetypes=[("テキストファイル", "*.txt"), ("すべてのファイル", "*.*")],
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if not lines:
                messagebox.showinfo("取込", "取り込む固有名詞がありませんでした。")
                return

            current_lines = [line.strip() for line in self.terms_text.get("1.0", tk.END).splitlines() if line.strip()]
            existing = set(current_lines)
            added = []
            skipped = 0
            for line in lines:
                if line in existing:
                    skipped += 1
                    continue
                added.append(line)
                existing.add(line)

            merged = current_lines + added
            self.terms_text.delete("1.0", tk.END)
            self.terms_text.insert("1.0", "\n".join(merged))
            if merged:
                self.terms_text.insert(tk.END, "\n")
            messagebox.showinfo("取込完了", f"{len(added)}件を追加しました。\n重複スキップ: {skipped}件")
        except Exception as e:
            messagebox.showerror("エラー", f"固有名詞ファイルの取り込みに失敗しました。\n\n{e}")

    def export_terms(self) -> None:
        terms = [line.strip() for line in self.terms_text.get("1.0", tk.END).splitlines() if line.strip()]
        if not terms:
            messagebox.showwarning("確認", "出力する固有名詞がありません。")
            return
        path = filedialog.asksaveasfilename(
            title="固有名詞ファイルを出力",
            defaultextension=".txt",
            initialfile="固有名詞.txt",
            filetypes=[("テキストファイル", "*.txt")],
        )
        if not path:
            return
        try:
            Path(path).write_text("\n".join(terms) + "\n", encoding="utf-8", newline="\n")
            messagebox.showinfo("出力完了", f"固有名詞を出力しました。\n\n{path}")
        except Exception as e:
            messagebox.showerror("エラー", f"固有名詞ファイルの出力に失敗しました。\n\n{e}")

    def clear_terms(self) -> None:
        if messagebox.askyesno("確認", "固有名詞欄をクリアしますか？"):
            self.terms_text.delete("1.0", tk.END)

    def submit(self) -> None:
        meeting = self.meeting_var.get().strip()
        if not meeting:
            messagebox.showwarning("確認", "会議名・案件名を入力してください。")
            return
        if not self.files:
            messagebox.showwarning("確認", "登録するファイルを1つ以上選択してください。")
            return

        base_dir = Path(str(self.config.get("base_dir", r"\\共有\文字起こし")))
        request_dir = base_dir / "文字起こし依頼"
        try:
            request_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror("エラー", f"共有フォルダーにアクセスできません:\n{request_dir}\n\n{e}")
            return

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        job_dir = unique_dir(request_dir / f"{safe_folder_name(meeting)}_{ts}")
        try:
            job_dir.mkdir(parents=True, exist_ok=False)
            copied: list[str] = []
            for src in self.files:
                dst = job_dir / src.name
                if dst.exists():
                    stem, suffix = dst.stem, dst.suffix
                    i = 2
                    while dst.exists():
                        dst = job_dir / f"{stem}_{i}{suffix}"
                        i += 1
                shutil.copy2(src, dst)
                copied.append(dst.name)

            terms = self.terms_text.get("1.0", tk.END).strip()
            if terms:
                (job_dir / "固有名詞.txt").write_text(terms, encoding="utf-8", newline="\n")

            instruction = self.prompt_text.get("1.0", tk.END).strip()
            (job_dir / "AIへの指示.txt").write_text(instruction, encoding="utf-8", newline="\n")

            info = {
                "会議名": meeting,
                "生成タイプ": self.gen_type_var.get(),
                "AIへの指示ファイル": "AIへの指示.txt",
                "作成日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "作成者": getpass.getuser(),
                "登録ファイル": copied,
            }
            (job_dir / "依頼情報.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

            # 必ず最後に作る
            (job_dir / "_UPLOAD_DONE.txt").write_text(f"upload completed\ncreated_at={datetime.now().isoformat()}\n", encoding="utf-8")
            messagebox.showinfo("登録完了", f"依頼を登録しました。\n\n{job_dir}")
            self.status_var.set(f"登録完了: {job_dir.name}")
        except Exception as e:
            messagebox.showerror("エラー", f"依頼登録に失敗しました。\n\n{e}")
            try:
                if job_dir.exists() and not (job_dir / "_UPLOAD_DONE.txt").exists():
                    shutil.rmtree(job_dir)
            except Exception:
                pass


def main() -> None:
    root = tk.Tk()
    app = SubmitApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
