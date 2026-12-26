"""Universal answer-card OMR pairing, quick answer paste/entry, and 1-drag bubble grid builder."""
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk, ImageDraw
from core import dialog_ui
from core.geometry import decode
from core.omr import detect, rect, suggest
from core.card_layout import (
    rails,
    detect_card_questions,
    parse_pasted_answers,
    default_card_rubric,
    grid_bubbles_from_rect,
)


def setup(app):
    """Pair detected bubble groups to questions (works both before and after entering answers)."""
    if app.locked():
        return
    project = app.project
    if project.get('runs'):
        messagebox.showinfo('已有成绩', '请在新作业批改前设置涂卡题。')
        return
    if not project.get('blank'):
        messagebox.showinfo('先导入答题卡', '请先在第 1 步导入空白答题卡或示范卡。')
        return
    if not project.get('questions'):
        project['questions'] = detect_card_questions(project['blank'], use_ocr=True, read_teacher_fills=app.teacher_answers.get())
        app.invalidate()
        app.refresh()
    questions = project['questions']

    win = tk.Toplevel(app.root)
    win.title('答题卡 · 核对涂卡选择题')
    win.transient(app.root)

    top_bar = ttk.Frame(win, padding=(14, 10))
    top_bar.pack(side='top', fill='x')
    ttk.Label(
        top_bar,
        text='绿框为本地自动识别到的涂卡选项组（批改时直接本地色块识别，不消耗大模型 Token）。可核对题号、切换单选/多选，或设为跳过。',
        wraplength=780,
    ).pack(anchor='w')

    foot = dialog_ui.action_bar(win)
    body = dialog_ui.form(win, (14, 6))
    rows = []

    for page, template in enumerate(project['blank'], 1):
        rgb = decode(template)
        img = Image.fromarray(rgb)
        w, h = img.size
        qs = [q for q in questions if q['page'] == page]
        groups = rails(rgb)[0] or detect(rgb)
        for g_idx, group in enumerate(groups, 1):
            # Prefer exact existing omr_boxes match first, then spatial suggest
            exact = next(
                (q for q in qs if q.get('omr_boxes') and len(q['omr_boxes']) == len(group)
                 and max(abs(a - b) for a, b in zip(rect(q['omr_boxes']), rect(group))) < .015),
                None,
            )
            match = exact or suggest(group, qs)
            candidates = list(qs)
            x, y, u, v = rect(group)
            left = max(0, int((x - .06) * w))
            top = max(0, int((y - .009) * h))
            crop = img.crop((left, top, min(w, int((u + .025) * w)), min(h, int((v + .009) * h))))
            draw = ImageDraw.Draw(crop)
            for a, b, c, d in group:
                draw.rectangle((a * w - left, b * h - top, c * w - left, d * h - top), outline='#0ca678', width=2)
            scale = min(340 / max(1, crop.width), 68 / max(1, crop.height))
            photo = ImageTk.PhotoImage(crop.resize((max(1, int(scale * crop.width)), max(1, int(scale * crop.height)))))

            line = ttk.Frame(body)
            line.pack(fill='x', pady=4)
            letters = 'ABCDEFGH'[:len(group)]
            ttk.Label(line, text=f'第{page}面 · {len(group)}项({letters[0]}-{letters[-1]})', width=16).pack(side='left', padx=(0, 6))
            label = ttk.Label(line, image=photo)
            label.image = photo
            label.pack(side='left', padx=(0, 8))

            names = ['跳过（不作涂卡）', f'＋ 新增为涂卡题（自动编号）'] + [
                f"题 {q.get('label', q['id'])} · {q.get('type', '')} · 答:{q.get('answer') or '未填'}"
                for q in candidates
            ]
            box = ttk.Combobox(line, state='readonly', width=30, values=names)
            if match in candidates:
                box.current(2 + candidates.index(match))
            else:
                box.current(1)
            box.pack(side='left', padx=4)

            is_multi = tk.BooleanVar(win, value=bool(match and '多选' in str(match.get('type', ''))))
            ttk.Checkbutton(line, text='多选', variable=is_multi).pack(side='left', padx=6)
            rows.append((page, box, candidates, group, is_multi))

    if not rows:
        win.destroy()
        messagebox.showinfo(
            '未自动检出标准选框',
            '未在空白卡上检出明显的封闭选项框。将打开整页题框编辑器，您可点顶部「＋ 框选生成涂卡题」一拖即可生成整块选择题框。',
        )
        app.template_editor()
        return

    def save():
        if app.locked() or project is not app.project or project.get('runs'):
            return
        chosen_existing = []
        new_items = []
        used_labels = {str(q.get('label', '')).strip() for q in questions}
        next_num = 1
        for page, box, cands, group, is_multi in rows:
            idx = box.current()
            if idx <= 0:
                continue
            qtype = '涂卡多选' if is_multi.get() else '涂卡单选'
            if idx == 1:
                while str(next_num) in used_labels:
                    next_num += 1
                lbl = str(next_num)
                used_labels.add(lbl)
                wb = [round(float(v), 6) for v in rect(group)]
                cells = [[round(float(c), 6) for c in cell] for cell in group]
                nq = dict(
                    id=f'P{page}:P{page}-Q{lbl}', page=page, label=lbl, type=qtype,
                    prompt=f'第 {lbl} 题', answer='', rubric='', confirmed=False,
                    needs_context=True, context_note='请录入本题参考答案',
                    bbox=wb[:], write_box=wb[:], omr_boxes=cells,
                    option_letters=list('ABCDEFGH'[:len(cells)]),
                    anchor=[(wb[0] + wb[2]) / 2, (wb[1] + wb[3]) / 2],
                    ink_row_y=(wb[1] + wb[3]) / 2,
                    layout_source='manual', layout_confirmed=True,
                )
                new_items.append(nq)
            else:
                q = cands[idx - 2]
                chosen_existing.append((q, group, qtype))

        if len({id(q) for q, _, _ in chosen_existing}) != len(chosen_existing):
            messagebox.showwarning('重复配对', '同一题号不能绑定两组涂卡框，请检查下拉选择。', parent=win)
            return

        for q in questions:
            q.pop('omr_boxes', None)
        for q, g, qtype in chosen_existing:
            cells = [[round(float(c), 6) for c in cell] for cell in g]
            wb = rect(cells)
            x, y, u, v = wb
            q.update(
                type=qtype, omr_boxes=cells, option_letters=list('ABCDEFGH'[:len(cells)]),
                write_box=wb, bbox=wb[:], anchor=[(x + u) / 2, (y + v) / 2],
                layout_source='manual', layout_confirmed=True, ink_row_y=(y + v) / 2,
            )
            if q.get('answer'):
                q['rubric'] = default_card_rubric(q, q['answer'])
                if not q.get('context_status_error'):
                    q['needs_context'] = False
            for k in ('auto_layout_note', 'choice_slot_box', 'slot_box'):
                q.pop(k, None)
        if new_items:
            questions.extend(new_items)
        project.pop('teacher_layout_approval', None)
        app.invalidate()
        app.refresh()
        app.checkpoint()
        win.destroy()
        app.template_editor()

    ttk.Button(foot, text='全部跳过', command=lambda: [b.current(0) for _, b, _, _, _ in rows]).pack(side='left')
    ttk.Button(foot, text='取消', command=win.destroy).pack(side='right', padx=(6, 0))
    ttk.Button(foot, text='保存涂卡设置并查看整页题框 →', command=save, style='Primary.TButton').pack(side='right')
    win.bind('<Escape>', lambda _: win.destroy())
    win.grab_set()
    win.focus_set()


def quick_answers_dialog(app):
    """Zero-API fast answer entry & smart paste dialog for answer cards and regular worksheets."""
    if app.locked():
        return
    project = app.project
    if not project.get('blank'):
        messagebox.showinfo('先导入试题或答题卡', '请先导入空白答题卡或试卷图片/PDF。')
        return
    if not project.get('questions'):
        if project.get('card_mode'):
            project['questions'] = detect_card_questions(project['blank'], use_ocr=True, read_teacher_fills=app.teacher_answers.get())
            app.invalidate()
            app.refresh()
        if not project.get('questions'):
            messagebox.showinfo('尚未识别题框', '未在页面上自动检出题目区域。请先点「查看 / 框选答题区」添加题框，或用 AI 识别题目。')
            return

    questions = project['questions']
    win = tk.Toplevel(app.root)
    win.title('快速录入 / 粘贴参考答案（免联网）')
    win.transient(app.root)

    header = ttk.Frame(win, padding=(16, 12))
    header.pack(side='top', fill='x')
    ttk.Label(header, text='快速粘贴或逐题填写答案', style='Title.TLabel').pack(anchor='w')
    ttk.Label(
        header,
        text='支持直接粘贴微信/文档答案（如：1-5 ECABD  6. town  7. parks  13-15 BAB  16. 言之有理即可），点「智能解析填入」即可自动匹配各题。',
        style='Muted.TLabel', wraplength=780,
    ).pack(anchor='w', pady=(4, 8))

    paste_row = ttk.Frame(header)
    paste_row.pack(fill='x')
    paste_text = tk.Text(paste_row, height=3, width=68, wrap='word')
    paste_text.pack(side='left', fill='x', expand=True, padx=(0, 8))

    foot = dialog_ui.action_bar(win)
    body = dialog_ui.form(win, (16, 8))

    # Table header
    thead = ttk.Frame(body)
    thead.pack(fill='x', pady=(0, 4))
    ttk.Label(thead, text='题号', width=8, font=('', 9, 'bold')).pack(side='left')
    ttk.Label(thead, text='批改方式 / 题型', width=16, font=('', 9, 'bold')).pack(side='left', padx=4)
    ttk.Label(thead, text='参考答案（单选填字母，多选如 ACD）', width=28, font=('', 9, 'bold')).pack(side='left', padx=4)
    ttk.Label(thead, text='评分说明（留空自动生成）', width=30, font=('', 9, 'bold')).pack(side='left', padx=4)

    field_rows = []
    entries = []
    type_choices = ['涂卡单选', '涂卡多选', '填空题', '选词填空', '简答题', '单选题']

    for idx, q in enumerate(questions):
        row = ttk.Frame(body)
        row.pack(fill='x', pady=2)
        lbl_var = tk.StringVar(win, value=str(q.get('label', idx + 1)))
        ttk.Entry(row, textvariable=lbl_var, width=7).pack(side='left')

        default_t = q.get('type') or ('涂卡单选' if q.get('omr_boxes') else '填空题')
        t_var = tk.StringVar(win, value=default_t)
        t_vals = ['涂卡单选', '涂卡多选'] if q.get('omr_boxes') else [t for t in type_choices if '涂卡' not in t]
        t_box = ttk.Combobox(row, textvariable=t_var, values=t_vals, state='readonly', width=14)
        t_box.pack(side='left', padx=4)

        a_var = tk.StringVar(win, value=str(q.get('answer', '')))
        a_ent = ttk.Entry(row, textvariable=a_var, width=28)
        a_ent.pack(side='left', padx=4)
        entries.append(a_ent)

        r_var = tk.StringVar(win, value=str(q.get('rubric', '')))
        ttk.Entry(row, textvariable=r_var, width=32).pack(side='left', padx=4, fill='x', expand=True)

        def jump_next(_e, cur=idx):
            if cur + 1 < len(entries):
                entries[cur + 1].focus_set()
                entries[cur + 1].selection_range(0, 'end')
        a_ent.bind('<Return>', jump_next)
        a_ent.bind('<Down>', jump_next)
        a_ent.bind('<Up>', lambda _e, cur=idx: entries[max(0, cur - 1)].focus_set())
        field_rows.append((q, lbl_var, t_var, a_var, r_var))

    status_var = tk.StringVar(win, value=f'共 {len(questions)} 题（其中涂卡题 {sum(bool(q.get("omr_boxes")) for q in questions)} 道本地批改）')

    def apply_paste():
        raw = paste_text.get('1.0', 'end').strip()
        if not raw:
            messagebox.showinfo('粘贴答案', '请先在上方输入框粘贴答案文本。', parent=win)
            return
        # Sync current labels into temporary proxies so parse_pasted_answers matches edited labels
        proxies = []
        for q, lbl_v, t_v, a_v, r_v in field_rows:
            p = dict(q, label=lbl_v.get().strip() or q.get('label', ''), type=t_v.get())
            proxies.append(p)
        count = parse_pasted_answers(raw, proxies)
        if not count:
            messagebox.showinfo('未匹配到题号', '未能自动解析出对应题号的答案，请按「1-5 ABCDE」或「1.A  2.B  6.town」格式粘贴，或在下方逐题填写。', parent=win)
            return
        for proxy, (_, _, t_v, a_v, r_v) in zip(proxies, field_rows):
            if proxy.get('answer'):
                a_v.set(proxy['answer'])
                t_v.set(proxy['type'])
                r_v.set(proxy.get('rubric', ''))
        status_var.set(f'已自动解析填入 {count}/{len(questions)} 道题答案，请核对后点右下角保存。')

    ttk.Button(paste_row, text='智能解析填入 ↓', style='Primary.TButton', command=apply_paste).pack(side='right')

    def save_all():
        if app.locked():
            return
        filled = 0
        for q, lbl_v, t_v, a_v, r_v in field_rows:
            lbl = lbl_v.get().strip() or str(q.get('label', ''))
            qtype = t_v.get().strip() or q.get('type', '填空题')
            ans = a_v.get().strip()
            rub = r_v.get().strip()
            if q.get('omr_boxes') and ans:
                letters = 'ABCDEFGH'[:len(q['omr_boxes'])]
                clean = ''.join(sorted({c for c in ans.upper() if c in letters}))
                if not clean:
                    messagebox.showwarning('选项超出范围', f'第 {lbl} 题只有 {letters} 共 {len(letters)} 个涂卡框，答案「{ans}」不在范围内。', parent=win)
                    return
                ans = clean
                if len(clean) > 1:
                    qtype = '涂卡多选'
            q['label'] = lbl
            q['type'] = qtype
            q['answer'] = ans
            if ans:
                q['rubric'] = rub or default_card_rubric(q, ans)
                if q.get('context_status_error'):
                    continue
                q['needs_context'] = False
                q.pop('context_note', None)
                q['confirmed'] = True
                filled += 1
            else:
                q['confirmed'] = False
                q['needs_context'] = True
        app.invalidate()
        app.refresh()
        app.checkpoint()
        win.destroy()
        app.status.set(f'已保存并确认 {filled}/{len(questions)} 道题参考答案。')
        if filled == len(questions) and app.tabs.index('current') == 0:
            app.tabs.select(1)

    ttk.Label(foot, textvariable=status_var, style='Muted.TLabel').pack(side='left')
    ttk.Button(foot, text='取消', command=win.destroy).pack(side='right', padx=(8, 0))
    ttk.Button(foot, text='保存并确认已填答案', style='Primary.TButton', command=save_all).pack(side='right')
    win.bind('<Escape>', lambda _: win.destroy())
    win.grab_set()
    if entries:
        entries[0].focus_set()


def create_bubble_grid_dialog(editor, drag_box):
    """Popup after dragging a rectangle in TemplateEditor to batch-generate 1..N OMR bubble questions."""
    win = tk.Toplevel(editor)
    win.title('批量生成涂卡选择题框')
    win.transient(editor)
    editor.grab_release()

    def close():
        win.destroy()
        if editor.winfo_exists():
            editor.grab_set()
            editor.lift()

    win.protocol('WM_DELETE_WINDOW', close)
    foot = dialog_ui.action_bar(win)
    body = dialog_ui.form(win, 16)

    existing_nums = [int(str(q.get('label', '')).strip()) for q in editor.qs if str(q.get('label', '')).strip().isdigit()]
    next_start = max(existing_nums, default=0) + 1

    # Guess rows x cols from aspect ratio of dragged rectangle
    bw = drag_box[2] - drag_box[0]
    bh = drag_box[3] - drag_box[1]
    guess_rows = max(1, min(20, round(bh / .024))) if bh > .032 else 1
    guess_cols = max(1, min(6, round(bw / .14))) if guess_rows == 1 and bw > .24 else 1

    start_var = tk.StringVar(win, value=str(next_start))
    rows_var = tk.StringVar(win, value=str(guess_rows))
    cols_var = tk.StringVar(win, value=str(guess_cols))
    opts_var = tk.StringVar(win, value='4')
    kind_var = tk.StringVar(win, value='涂卡单选')
    orient_var = tk.StringVar(win, value='横排选项 [A][B][C][D]')
    replace_var = tk.BooleanVar(win, value=True)

    ttk.Label(body, text='按框选范围自动均分涂卡区', style='Title.TLabel').pack(anchor='w')
    ttk.Label(
        body,
        text='框选整块涂卡区（不要把左侧印刷题号圈进框内），自动生成每题的本地色块识别网格。多行多列默认按「先竖列、后横列」编号。',
        style='Muted.TLabel', wraplength=430,
    ).pack(anchor='w', pady=(4, 10))

    fields = [
        ('起始题号', ttk.Entry(body, textvariable=start_var, width=10)),
        ('行数（竖向几排题）', ttk.Spinbox(body, from_=1, to=40, textvariable=rows_var, width=8)),
        ('列数（横向几组题）', ttk.Spinbox(body, from_=1, to=10, textvariable=cols_var, width=8)),
        ('每题选项数（2=AB，4=ABCD…）', ttk.Combobox(body, textvariable=opts_var, values=['2', '3', '4', '5', '6', '7', '8'], state='readonly', width=8)),
        ('题型', ttk.Combobox(body, textvariable=kind_var, values=['涂卡单选', '涂卡多选'], state='readonly', width=12)),
        ('选项排列方向', ttk.Combobox(body, textvariable=orient_var, values=['横排选项 [A][B][C][D]', '竖排选项'], state='readonly', width=20)),
    ]
    for title, widget in fields:
        r = ttk.Frame(body)
        r.pack(fill='x', pady=3)
        ttk.Label(r, text=title).pack(side='left')
        widget.pack(side='right')

    ttk.Checkbutton(body, text='若同页已有相同题号，直接更新其涂卡框（保留已有答案）', variable=replace_var).pack(anchor='w', pady=(8, 0))

    def generate():
        try:
            start_no = int(start_var.get().strip())
            r_cnt = int(rows_var.get().strip())
            c_cnt = int(cols_var.get().strip())
            o_cnt = int(opts_var.get().strip())
            if start_no < 1 or not (1 <= r_cnt <= 50) or not (1 <= c_cnt <= 15) or not (2 <= o_cnt <= 8):
                raise ValueError
        except ValueError:
            messagebox.showerror('参数错误', '请填写有效的正整数题号、行数、列数与选项数（2～8）。', parent=win)
            return
        orient = 'vertical' if '竖排' in orient_var.get() else 'horizontal'
        groups = grid_bubbles_from_rect(drag_box, r_cnt, c_cnt, o_cnt, orientation=orient)
        editor.undo_qs = [dict(q) for q in editor.qs]
        letters = list('ABCDEFGH'[:o_cnt])
        qtype = kind_var.get()
        page_no = editor.page_no

        last_q = None
        for offset, cells in enumerate(groups):
            lbl = str(start_no + offset)
            wb = rect(cells)
            existing = next((q for q in editor.qs if q.get('page') == page_no and str(q.get('label', '')).strip() == lbl), None) if replace_var.get() else None
            if existing is not None:
                existing.update(
                    type=qtype, omr_boxes=cells, option_letters=letters,
                    write_box=wb, bbox=wb[:],
                    anchor=[(wb[0] + wb[2]) / 2, (wb[1] + wb[3]) / 2],
                    ink_row_y=(wb[1] + wb[3]) / 2,
                    layout_source='manual', layout_confirmed=True,
                )
                if existing.get('answer'):
                    existing['rubric'] = default_card_rubric(existing, existing['answer'])
                    if not existing.get('context_status_error'):
                        existing['needs_context'] = False
                for k in ('auto_layout_note', 'choice_slot_box', 'slot_box'):
                    existing.pop(k, None)
                last_q = existing
            else:
                qid = f'P{page_no}:P{page_no}-Q{lbl}'
                used_ids = {q['id'] for q in editor.qs}
                suffix = 2
                while qid in used_ids:
                    qid = f'P{page_no}:P{page_no}-Q{lbl}-{suffix}'
                    suffix += 1
                nq = dict(
                    id=qid, page=page_no, label=lbl, type=qtype,
                    prompt=f'第 {lbl} 题', answer='', rubric='',
                    confirmed=False, needs_context=True, context_note='请录入本题参考答案',
                    bbox=wb[:], write_box=wb[:], omr_boxes=cells, option_letters=letters,
                    anchor=[(wb[0] + wb[2]) / 2, (wb[1] + wb[3]) / 2],
                    ink_row_y=(wb[1] + wb[3]) / 2,
                    layout_source='manual', layout_confirmed=True,
                )
                editor.qs.append(nq)
                last_q = nq

        # Refresh TemplateEditor combobox and redraw
        editor.pick.configure(values=[f"P{q['page']} {q['label']} ({q.get('type', '')})" for q in editor.qs])
        if last_q in editor.qs:
            editor.pick.current(editor.qs.index(last_q))
        close()
        editor.choose()

    ttk.Button(foot, text='取消', command=close).pack(side='left')
    ttk.Button(foot, text='生成涂卡框', style='Primary.TButton', command=generate).pack(side='right')
    win.bind('<Escape>', lambda _: close())
    win.grab_set()
    win.focus_set()
