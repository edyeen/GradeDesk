import copy, uuid, time
from core.geometry import check_box, map_point, map_box
from core.marks import CHECK_VERDICTS, valid_box, padded, variant
from core.layout import output_issue, row_incomplete_review_reason

def pairing_columns(fronts, backs, reverse=False):
    """Display paper order, including the backs that have yet to be scanned."""
    total=max(len(fronts),len(backs))
    front=list(fronts)+[None]*(total-len(fronts))
    back=list(backs)+[None]*(total-len(backs))
    return front, back[::-1] if reverse else back


def append_duplex_pdf(pending, pages):
    """Append ordered pairs without reversing or filling unrelated vacancies."""
    if not pages or len(pages)%2:
        raise ValueError(f'双面作业共 {len(pages)} 页。请保留空白背面，按正、背交替提供偶数页。')
    fronts,backs=pairing_columns(pending['fronts'],pending['backs'],pending['reverse'])
    if any((f is None)!=(b is None) for f,b in zip(fronts,backs)):
        raise ValueError('已有未配对的单面页，请先补齐或移除，再追加双面作业。')
    pending.update(fronts=fronts+pages[::2],backs=backs+pages[1::2],reverse=False)


def append_scan_pages(slots, pages):
    """Fill vacated slots in feed order without shifting scanned pages."""
    fresh=iter(pages)
    slots[:]=[next(fresh,None) if page is None else page for page in slots]
    slots.extend(fresh)


def edit_pairing_page(pending, side, row, *, target=None, replacement=None):
    front,back=pairing_columns(pending['fronts'],pending['backs'],pending['reverse'])
    column=front if side=='fronts' else back
    if column[row] is None:return
    if target is None:column[row]=replacement
    else:column[row],column[target]=column[target],column[row]
    pending[side]=column[::-1] if side=='backs' and pending['reverse'] else column


def pair_pages(fronts, backs, reverse=False):
    if not any(page is not None for page in fronts):raise ValueError('请先扫描正面')
    duplex=backs is not None
    front,back=pairing_columns(fronts,backs or [],reverse)
    rows=[(f,b) for f,b in zip(front,back) if f is not None or b is not None]
    if duplex and any(f is None or b is None for f,b in rows):
        raise ValueError('有纸张缺少正面或背面。请拖动配对，或补扫缺少的页面。')
    return [{'id':uuid.uuid4().hex,'name':f'{i:03d}','pages':[f,b] if duplex else [f],
             'mapping':[1,2] if duplex else [1]} for i,(f,b) in enumerate(rows,1)]

def reanchor(results, questions, registrations, paper):
    """Stable check anchor from one confirmed template; wrong circles from local handwriting."""
    byid={q['id']:q for q in questions}
    for r in results:
        q=byid[r['id']];reg=registrations[str(r['page'])];roi=q['write_box']
        r['registration']=copy.deepcopy(reg);r['template_anchor']=q['anchor'][:];r['check_mm']=8
        if r.get('is_blank'):
            b=q.get('number_bbox');r['position_pending']=not valid_box(b)
            if valid_box(b):r['mark_box']=map_box(padded(b,.004,.003),reg)
        elif r['verdict'] in CHECK_VERDICTS:
            r['mark_box']=check_box(map_point(q['anchor'],reg),paper,8);r['position_pending']=False
        else:
            b=r.get('answer_bbox')
            # Require returned writing bounds to lie in the teacher-approved writing area.
            good=valid_box(b) and roi[0]-.01<=b[0]<b[2]<=roi[2]+.01 and roi[1]-.01<=b[1]<b[3]<=roi[3]+.01
            r['position_pending']=not good
            if good:r['mark_box']=map_box(padded(b,.004,.003),reg)
        r.setdefault('mark_box',[.45,.45,.55,.55]);r['check_style']=variant(r['id']);r['reviewed']=False
        r['geometry_note']='模板统一落点' if r['verdict'] in CHECK_VERDICTS else ('书写范围待手动确认' if r['position_pending'] else '学生书写范围')
    return results

def latest_runs(project, batch_id):
    out={}
    for run in project['runs']:
        if run.get('comparison_only'):continue
        s=project['submissions'][run['submission']]
        if s.get('batch_id')==batch_id and not s.get('excluded') and run['revision']==project['revision']:out[run['submission']]=run
    return out

def offset_for(project, batch_id, page):
    settings=project.setdefault('settings',{})
    global_xy=settings.get('printer_offset',[0,0])
    local=settings.get('batch_offsets',{}).get(batch_id,{}).get(str(page),[0,0])
    return [float(global_xy[i])+float(local[i]) for i in (0,1)]

def print_plan(project,batch_id,side,reverse=False,require_calibration=True,*,sheet_numbers='',skip_teacher=False):
    from core.print_reframe import print_frames,page_key,sheet_projection,scan_edges
    from core.paper_view import PaperViews
    paper=project.get('settings',{}).get('paper',[195,270])
    views=PaperViews(project,paper)
    frames=print_frames(project,batch_id,side)
    blank=project.get('blank',[])
    template_key=page_key(blank[side-1]) if frames and 1<=side<=len(blank) else None
    batch=[i for i,s in enumerate(project['submissions']) if s.get('batch_id')==batch_id]
    numbers={i:n for n,i in enumerate(batch,1)}
    indices=[i for i in batch if not project['submissions'][i].get('excluded')]
    if skip_teacher:
        indices=[i for i in indices if not project['submissions'][i].get('teacher_scored')]
    runs=latest_runs(project,batch_id)
    if not indices:raise ValueError('该批次没有提交')
    if sheet_numbers.strip():
        from core.paper_setup import select_sheets
        selected=select_sheets([dict(sheet_no=numbers[i],index=i) for i in indices],sheet_numbers)
        indices=[p['index'] for p in selected]
    from core.paper_scores import stamps, settings as score_settings
    show_scores = side == 1 and score_settings(project)['enabled']
    paper_stamps = stamps(project) if show_scores else {}
    plans=[]
    for i in indices:
        s=project['submissions'][i];run=runs.get(i)
        if not run:raise ValueError(s['name']+'尚未完成批改')
        if side not in s['mapping']:raise ValueError('该批次缺少所选面')
        rows=[r for r in run['results'] if r['page']==side]
        if not rows:raise ValueError(f"{s['name']}第{side}面没有批改结果")
        pending=[f"{r.get('label',r.get('id','该题'))}（{why}）" for r in rows if (why:=(output_issue(r) or row_incomplete_review_reason(run,r)))]
        if pending:
            raise ValueError(f"{s['name']} 第{side}面："+'、'.join(pending[:4])+
                             (f" 等{len(pending)}题" if len(pending)>4 else ''))
        from core.layout import calibration_valid
        projection=None
        by_scan=False
        auto=None
        if run.get('coordinate_space')=='template':
            frame=frames.get(s.get('id'))
            if side<=len(project.get('blank',[])):
                template=project['blank'][side-1]
                try:
                    auto=views.plane(run,side)
                    if auto is not None:
                        projection=auto
                    else:
                        projection,by_scan=sheet_projection(template,run,s,side,paper,
                                                            project.get('card_mode'),frame,template_key)
                except ValueError as exc:
                    raise ValueError(f'原纸 {numbers[i]:03d} · {exc}') from exc
            elif frame:raise ValueError('缺少对应试题模板，无法使用套印基准。')
            else:
                scan = s['pages'][s['mapping'].index(side)]
                reg = run.get('registrations', {}).get(str(side), {})
                scan_edges(scan, reg, project.get('settings', {}).get('paper', [195,270]))
            if require_calibration and i==indices[-1] and not calibration_valid(project,batch_id,side):raise ValueError(f'第{side}面全部题通过后，还需确认首份打印位置。请在第4步选首份，再从「更多工具」确认首份此面打印位置。')
        else:
            raise ValueError('旧版结果使用扫描坐标，请重新批改此批次以使用固定模板打印')
        output_rows=copy.deepcopy(rows)
        missing=[r for r in output_rows if not valid_box(r.get('mark_box'))]
        if missing:
            corner_marks(project,run,missing)
        plans.append({'batch_id':batch_id,'paper_id':s.get('id') or i,'submission':i,'student':s['name'],'sheet_no':numbers[i],'page':side,'rows':output_rows,
                      'scan':s['pages'][s['mapping'].index(side)],'projection':projection,'student_scan':by_scan})
        if show_scores:
            plans[-1]['paper_stamp'] = paper_stamps.get(i)
        if auto is not None:
            plans[-1].update(master_note=views.summary(batch_id,side), aligned=run['review_pages'][str(side)])
    return list(reversed(plans)) if reverse else plans


def review_entries(project):
    """Newest active result per physical paper, never worker completion order."""
    subs=project['submissions']
    current={r['submission']:i for i,r in enumerate(project['runs'])
             if not r.get('comparison_only') and r.get('revision')==project['revision']}
    names={b['id']:b.get('name','') for b in project.get('batches',[])}
    counts={}
    entries=[]
    for i,s in enumerate(subs):
        bid=s.get('batch_id')
        n=counts[bid]=counts.get(bid,0)+1
        if s.get('excluded') or i not in current:continue
        idx=current[i]
        mode=project['runs'][idx].get('grading_mode','')
        mode={'fast':'快速','precise':'精确','economy':'经济'}.get(mode,mode)
        entries.append((idx,f"原纸 {n:03d} · {names.get(bid) or s.get('name','')} · {mode}"))
    return entries


def corner_marks(project,run,rows=None):
    """Visible symbols use the approved answer field, never the handwriting bbox."""
    if run.get('coordinate_space')!='template' or run.get('revision')!=project.get('revision'):return
    from core.print_geometry import physical_box
    width,height=project.get('settings',{}).get('paper',[195,270])
    questions={q['id']:q for q in project.get('questions',[])}
    for row in run['results'] if rows is None else rows:
        q=questions.get(row.get('id'))
        if not q or q.get('page')!=row['page'] or row.get('position_pending'):continue
        if q.get('omr_boxes'):
            from core.omr_marks import place
            place(row,q,[width,height],run=run,questions=questions.values())
            continue
        box=q.get('write_box')
        if not valid_box(box):continue
        reg=run.get('registrations',{}).get(str(row['page']),{})
        # Converted historical results may still reference the pre-migration template.
        if reg.get('reframed_saved_results') and not row.get('corner_target'):continue
        frame=reg.get('print_frame')
        if frame:
            box=physical_box(box,frame)
            if not valid_box(box):continue
        if row.get('template_mark_fallback') and not (row.get('manual_mark') or row.get('teacher_position')):
            from core.layout import center_write_mark
            if not output_issue(row) and center_write_mark(row,box,[width,height]):
                row['corner_target']=row['mark_box'][:]
            continue
        x,y,u,v=box
        target=[max(x,u-5.2/width),max(y,v-4.2/height),u,v]
        ellipse=row.get('verdict')=='incorrect' and row['page'] not in project.get('legacy_corner_pages',[])
        if ellipse:target=list(box)
        if (row.get('manual_mark') or row.get('teacher_position')) and valid_box(row.get('mark_box')):
            if row.get('corner_target') is None or row.get('corner_target') == target:
                row['corner_target'] = target[:]
                continue
            row.setdefault('previous_manual_box', row['mark_box'][:])
            row.pop('manual_mark', None)
        if 'comparison_tick' in row:
            from core.fraction_symbols import keep_comparison_tick
            if keep_comparison_tick(row, q, (width, height), frame):
                continue
            row.pop('comparison_tick')
        row.update(mark_box=target,corner_target=target[:],mark_target='答题框' if ellipse else '题框右下角',
                   geometry_note='错题圈贴合答题框' if ellipse else '批注固定在本题答题框右下角')
