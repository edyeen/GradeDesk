"""从教师勾选的归档题目生成可手写的订正单，不读取原卷图像，不调用模型。"""
from hashlib import sha256
import json
from math import ceil
import re

from core.learning import PAPER_SIZES


def recent_exercises(records):
    return sorted((row for row in records if row['reviewed'] and row['verdict'] in ('incorrect', 'partial')),
                  key=lambda row: row['date'], reverse=True)[:120]


def correction_key(class_id, row):
    """绑定当前的归档快照，避免切班或重批后凭题号取回别的记录。"""
    fields=('student_id', 'assignment_id', 'batch_id', 'question_id', 'date', 'assignment_name',
            'ordinal', 'question_type', 'prompt', 'verdict', 'is_blank', 'expected', 'transcription')
    snapshot=[class_id, *(row.get(k) for k in fields)]
    return sha256(json.dumps(snapshot,ensure_ascii=False).encode('utf-8')).hexdigest()


def select_exercises(records, class_id, student_id, keys):
    if not student_id or not class_id or not keys:
        raise ValueError('请选一位学生，并勾选需要订正的题目。')
    if len(keys)!=len(set(keys)):
        raise ValueError('勾选的题目有重复，请重新选择。')
    available={correction_key(class_id, r):r for r in recent_exercises(records)
               if r.get('student_id')==student_id}
    if not set(keys).issubset(available):
        raise ValueError('学生或题目记录已变化，请刷新学情后重新选择。')
    # 只向排版层提供必要的作业信息。题干来自归档，需对照原卷中的图形与材料。
    return [{k:available[key].get(k) for k in ('assignment_name','date','ordinal','question_type',
                                               'prompt','verdict','is_blank')} for key in keys]


def _clean(value):
    return ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', str(value or '')).split())


def _fit(font, text, size, width):
    if font.text_length(text,size)<=width:
        return text
    text=text[:180]
    while text and font.text_length(text+'…',size)>width:
        text=text[:-1]
    return text+'…'


def correction_pdf(entries, paper):
    """Use the same bundled CJK font and layout units as the class report."""
    import fitz
    from core.stat_sheet import Canvas, INK, MM, MUTED, wrap

    if not entries or paper not in PAPER_SIZES:
        raise ValueError('请选题并确认订正单纸型。')
    width,height=(mm*MM for mm in PAPER_SIZES[paper])
    ink=(.04,.36,.34)
    line=(.68,.74,.77)
    light=(.89,.94,.93)
    margin=12*MM
    right=width-margin
    area=right-margin
    total=len(entries)
    pages=ceil(total/4)
    n=0

    with fitz.open() as doc:
        font=fitz.Font('china-s')
        for page_no in range(1,pages+1):
            page=doc.new_page(width=width,height=height)
            canvas=Canvas(page,font)
            def label(x,y,text,size=10,color=INK):
                canvas.text(x,y,text,size,color)
            def align_right(y,text,size=10,color=INK):
                label(right-font.text_length(text,size),y,text,size,color)
            def rule(start,y,end,color=line,stroke=.5):
                page.draw_line((start,y),(end,y),color=color,width=stroke)
            label(margin,44,'个人订正单',19,ink)
            for x,caption in ((right-209,'姓名'),(right-99,'日期')):
                label(x,43,caption,10,MUTED)
                rule(x+26,45,x+98)
            label(margin,64,'对照原卷找到题目，写出订正和理由。长题、图表及材料以原卷为准。',9,MUTED)
            rule(margin,75,right,ink,1.2)
            # 将末页少量题均匀分配，避免 5 题时最后一页只剩 1 题。
            count=ceil((total-n)/(pages-page_no+1))
            block=(height-120)/count
            for slot in range(count):
                entry=entries[n]
                n+=1
                top=85+slot*block
                x=margin+33
                page.draw_rect(fitz.Rect(margin,top,margin+25,top+18),color=None,fill=light)
                number=f'{n:02d}'
                label(margin+(25-font.text_length(number,9.5))/2,top+13,number,9.5,ink)
                status='半对' if entry['verdict']=='partial' else '未答' if entry['is_blank'] else '答错'
                source=_clean(entry['date'])+'   '+_clean(entry['assignment_name'])
                # 归档中只有整份作业的全局序号。卷上每个大题可能从 1 重新编号。
                ordinal=f"题序 {entry['ordinal']}" if entry.get('ordinal') else '原题'
                kind=_fit(font,_clean(entry['question_type']),9,65)
                tail='   '+ordinal+' · '+kind
                room=max(32,right-x-font.text_length(tail,9)-40)
                label(x,top+13,_fit(font,source,9,room)+tail,9,MUTED)
                align_right(top+13,status,9.5,ink)
                prompt=_clean(entry['prompt'])
                if not prompt:
                    prompt='请对照原卷完成本题订正。'
                limit=2 if count==4 else 3 if count==3 else 5
                phrases=wrap(prompt[:1200],font,11,area-12)
                for i in range(1,len(phrases)):
                    if phrases[i] and phrases[i][0] in '。，、？！：；）”」':
                        phrases[i-1]+=phrases[i][0]
                        phrases[i]=phrases[i][1:]
                phrases=[p for p in phrases if p]
                lines=phrases[:limit]
                if len(phrases)>limit or len(prompt)>1200:
                    lines[-1]=_fit(font,lines[-1]+'…',11,area-3)
                for index,phrase in enumerate(lines):
                    label(margin,top+39+index*15,phrase,11)
                start=top+39+(len(lines)-1)*15+30
                last=top+block-21
                rows=max(2,int((last-start)/22)+1)
                for i in range(rows):
                    y=start+(last-start)*i/(rows-1)
                    if i==0:label(margin,y-3,'订正',9,ink)
                    if i==rows-1:label(margin,y-3,'理由',9,ink)
                    rule(x,y,right)
                if slot+1<count:rule(margin,top+block-6,right,light,.8)
            label(margin,height-27,'纸羽 · 共 '+str(total)+' 题',9,MUTED)
            align_right(height-27,f'第 {page_no} / {pages} 页',9,MUTED)
            canvas.finish()
        try:doc.subset_fonts()
        except (ValueError,ImportError,RuntimeError):pass
        return doc.tobytes(garbage=3,deflate=True),pages
