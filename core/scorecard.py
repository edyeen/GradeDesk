"""Class scorecard. No OCR or model requests."""
from pathlib import Path
import os,re
import fitz
from core.batching import latest_runs
from core.marks import score
from core.paper_scores import maximum, weighted
from core.classrooms import ordered_students
from core.project_stats import check_batch_class,confirmed_student_id,score_issue

def collect(project,batch,room):
    check_batch_class(batch,room)
    bid=batch['id']
    runs=latest_runs(project,bid)
    qs=project['questions']
    roster={s['id']:s['name'] for s in ordered_students(room['students'])}
    roster.update({s['id']:s['name'] for s in room['students']})
    rows=[];used=set();anonymous=0
    papers=((idx,s) for idx,s in enumerate(project['submissions']) if s.get('batch_id')==bid)
    for i,(idx,s) in enumerate(papers,1):
        if s.get('excluded'):continue
        run=runs.get(idx,{})
        mapping={r['id']:r for r in run.get('results',[])}
        pts=[]
        for q in qs:
            r=mapping.get(q['id'])
            issue=score_issue(q,r,run,s)
            if issue:
                room_name=room.get('name') or room.get('id') or batch.get('name') or bid
                label=q['id']
                if q.get('label') and q['label']!=label:label=f"{q['label']}（{label}）"
                raise ValueError(f"班级 {room_name} · 原纸 {i:03} · 题号 {label}：{issue}。")
            pts.append(score(r))
        sid=confirmed_student_id(s)
        if sid and sid in used:raise ValueError('同一名学生有多张卷，请先核对名单。')
        if sid in roster:used.add(sid)
        else:anonymous+=1
        rows.append((weighted(qs,pts),i,roster.get(sid,f'卷{i:03}'),pts))
    if not rows or not qs:raise ValueError('没有可统计的作业。')
    rows.sort(key=lambda r:-r[0])
    missing=set(batch.get('absent_student_ids',[]))
    tail=[(name,'未提交' if not anonymous or sid in missing else '待确认') for sid,name in roster.items() if sid not in used]
    rates=[sum(t[3][j] for t in rows)/len(rows) for j in range(len(qs))]
    return rows,tail,rates

def render(project,batch,room,paper,title=None):
    title=' '.join((title or batch.get('name') or '').split())
    rows,tail,rates=collect(project,batch,room)
    doc=fitz.open()
    pg=doc.new_page(width=paper[0]*72/25.4,height=paper[1]*72/25.4)
    L=20;R=pg.rect.width-L;X=L+81;W=(R-X)/len(rates)
    h=min(17,(pg.rect.height-139)/(len(rows)+len(tail)))
    if h<7 or W<7:raise ValueError('当前纸张过小，请换较大纸型后再输出成绩单。')
    import sys
    if sys.platform=='darwin':
        font_pairs=[
            ('/System/Library/Fonts/Hiragino Sans GB.ttc','/System/Library/Fonts/STHeiti Light.ttc','/System/Library/Fonts/Supplemental/Songti.ttc'),
            ('/System/Library/Fonts/STHeiti Medium.ttc','/System/Library/Fonts/Hiragino Sans GB.ttc','/System/Library/Fonts/Supplemental/Songti.ttc'),
        ]
        fonts=[]
        for candidates in font_pairs:
            chosen=next((Path(p) for p in candidates if Path(p).is_file()),None)
            fonts.append(fitz.Font(fontfile=str(chosen)) if chosen else fitz.Font('china-s'))
    else:
        folder=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'
        fonts=[]
        for name in ['msyh.ttc','msyhbd.ttc']:
            f=folder/name
            fonts.append(fitz.Font(fontfile=str(f)) if f.exists() else fitz.Font('china-s'))
    writer=fitz.TextWriter(pg.rect)
    def txt(x,y,t,size=8,b=False,align=.5,limit=None):
        font=fonts[int(b)]
        w=font.text_length(t,fontsize=size)
        if limit and w>limit:size*=limit/w;w=limit
        writer.append((x-w*align,y+size*.37),t,font=font,fontsize=size)
    def rect(x,y,w,h,g):
        pg.draw_rect((x,y,x+w,y+h),color=None,fill=(g,)*3)
    def line(x,y,u,v,g=.72,l=.35):
        pg.draw_line((x,y),(u,v),color=(g,)*3,width=l)
    def cell(x,y,v):
        z=min(11.7,h-2,W-2)/2
        pg.draw_rect((x-z,y-z,x+z,y+z),color=(.7,)*3,width=.32,fill=((1 if v is None or v else .805),)*3)
        if v:pg.draw_polyline([(x-z*.58,y),(x-z*.2,y+z*.4),(x+z*.58,y-z*.44)],width=.98,color=(.16,)*3,lineCap=1,lineJoin=1)
        if v==.5:line(x,y-z*.5,x+z*.5,y,.15,1)
    rect(L,19,3,17,.16)
    txt(L+10,27,room['name'].removesuffix('班')+' 班   '+title+' 作业成绩单',14,True,0,(R-L)*.48)
    txt(R,28,f'{len(rows)} 份   /   满分 {maximum(project["questions"]):g} 分   /   平均 {sum(r[0] for r in rows)/len(rows):.2f} 分',9,True,1,(R-L)*.48)
    txt(L,49,'按总分从高到低排列，同分按原卷顺序排列',8,False,0,(R-L)*.53)
    for i,(v,t) in enumerate([(1,'正确'),(.5,'半对'),(0,'错误')]):
        x=R-(3-i)*min(50,(R-L)*.14)
        cell(x,49,v);txt(x+9,49,t,7,False,0)
    rect(L,62,R-L,44,.94)
    line(L,62,R,62,.22,.8)
    txt(L+23,76,'姓名',9,True);txt(L+63,76,'总分',9,True)
    txt(L+40,98,'逐题正确率',8,True)
    groups=[]
    for j,q in enumerate(project['questions']):
        m=re.search(r'Q(\d+)[-_.](\d+)',q['id'],re.I)
        group=m[1] if m else str(q.get('group') or '题号')
        if not groups or groups[-1][0]!=group:groups.append((group,j))
        x=X+(j+.5)*W
        txt(x,83,m[2] if m else str(j+1),7.8,True,limit=W-1)
        txt(x,98,f'{rates[j]:.0%}',7,True,limit=W-1)
    for (name,j),(_,k) in zip(groups,groups[1:]+[('',len(rates))]):
        label='第'+name+'大题' if name.isdigit() else name
        txt(X+(j+k)*W/2,69,label,8,True,limit=(k-j)*W-2)
        line(X+j*W,62,X+j*W,106+h*len(rows))
    line(X,76,R,76);line(L,90,R,90);line(L,106,R,106,.3,.6)
    for m,(total,i,name,pts) in enumerate(rows):
        y=106+(m+.5)*h
        txt(L+23,y,name,min(h*.7,8.5),limit=45)
        txt(L+63,y,f'{total:g}',min(h*.7,9),True,limit=31)
        for j,v in enumerate(pts):cell(X+(j+.5)*W,y,v)
        if (m+1)%5==0:line(L,y+h/2,R,y+h/2,.62,.4)
    end=106+len(rows)*h
    line(L+46,62,L+46,90);line(L+46,106,L+46,end)
    line(L,end,R,end,.22,.8)
    for name,state in sorted(tail,key=lambda t:t[1]=='未提交'):
        txt(L+23,end+h/2,name,min(h*.7,8.5),limit=45)
        txt(L+63,end+h/2,state,min(h*.7,8),True)
        for j in range(len(rates)):cell(X+(j+.5)*W,end+h/2,None)
        end+=h
    note='仅统计已交卷，半对计 0.5 分。'
    if any(v=='待确认' for _,v in tail):note+='未配对或未确认归属的试卷按卷号列出，待确认者暂不计缺交。'
    txt(L,end+11,note,7.4,False,0,R-L-60)
    txt(R,end+11,'纸羽 GradeDesk',7,True,1)
    writer.write_text(pg,color=(.12,)*3)
    doc.subset_fonts()
    return doc.tobytes(deflate=True,garbage=4)
