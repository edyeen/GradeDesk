"""定位电子卷的带圈题号计算阵列，避免把分数线当成横线作答位。"""
from collections import Counter
from statistics import median
import re

from core.marks import valid_box

NUMBERS = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'
HEADING = re.compile('计算|简算|脱式|四则|混合运算')
CALC = re.compile('计算|简算|脱式|运算|简便|算一算|算式')


def extract_grid(page, fields):
    """只保存经几何验证的题号与单元区域。不保存 PDF 文字。"""
    if page.rotation or any(f.get('kind')=='table_cell' or
                            set(f.get('slot_kinds',()))-{'vector_line'} for f in fields):
        return
    w,h = page.rect.width,page.rect.height
    if not w or not h:
        return
    anchors = {}
    headings = []
    for x,y,u,v,token,*_ in page.get_text('words'):
        if len(token)==1 and token in NUMBERS:
            n = NUMBERS.index(token)+1
            b = [x/w,y/h,u/w,v/h]
            if n in anchors or not valid_box(b) or not .005<(v-y)/h<.06:
                return
            anchors[n] = b
        elif re.search('[\u4e00-\u9fff]',token):
            headings.append((y/h,token))
    if len(anchors)<4 or set(anchors)!=set(range(1,len(anchors)+1)):
        return
    top = anchors[1][1]
    if not any(y<top and HEADING.search(t) for y,t in headings):
        return
    if any(y>=top-.003 and y<.955 for y,t in headings):
        return  # 含其他题型，不推断每格末边。
    rows = []
    for n in range(1,len(anchors)+1):
        x,y,u,v = anchors[n]
        if not rows or y-anchors[rows[-1][0]][1]>.018:
            rows.append([])
        elif y<anchors[rows[-1][0]][1]-.018 or x-anchors[rows[-1][-1]][0]<.105:
            return
        rows[-1].append(n)
    if len(rows)<2 or len({len(row) for row in rows})!=1 or not 2<=len(rows[0])<=5:
        return
    if any(max(xs)-min(xs)>.09 for xs in ([anchors[n][0] for n in col] for col in zip(*rows))):
        return
    ys = [min(anchors[n][1] for n in row) for row in rows]
    gaps = [y-x for x,y in zip(ys,ys[1:])]
    if min(gaps)<.065 or max(gaps)>.34 or max(gaps)>min(gaps)*1.45:
        return
    grid = {}
    for i,row in enumerate(rows):
        bottom = ys[i+1]-.021 if i+1<len(ys) else min(.958,ys[i]+median(gaps)-.021)
        for j,n in enumerate(row):
            box = anchors[n]
            right = anchors[row[j+1]][0]-.009 if j+1<len(row) else .965
            area = [max(.001,box[0]-.009),max(.001,ys[i]-.021),right,bottom]
            if not valid_box(area) or area[2]<box[2]+.055 or area[3]<box[3]+.02:
                return
            grid[str(n)] = [box,area]
    return grid


def native_pages(pages):
    """仅在数学 1.2 的识题副本上跳过分数线。旧项目照常使用原生填空。"""
    from core.math_judgments import fields_for_math
    return [dict(p,native_fields=[] if p.get('native_math_grid') else fields_for_math(p['native_fields']))
            if p.get('native_fields') else p for p in pages]


def _index(q):
    match = re.fullmatch(r'(?:[一二三四五六七八九十]+[、.·-])?(['+NUMBERS+r']|[1-9]\d?)',
                         str(q.get('label','')).strip())
    if match:
        s = match[1]
        return str(NUMBERS.index(s)+1) if s in NUMBERS else s


def apply_grid(items,original,grid):
    from core.math_layout import _apply, _protected
    if not isinstance(grid,dict) or len(grid)<4 or Counter(_index(q) for q in items)!=Counter(grid.keys()):
        return 0
    pending = []
    for q in items:
        orig = original.get(q['id'],q)
        key = _index(orig)
        if (key!=_index(q) or key not in grid or not CALC.search(str(orig.get('type',''))+' '+str(orig.get('group','')))
                or re.search('判断|填空|涂卡|应用|选择|解答',str(orig.get('type','')))):
            return 0
        entry = grid[key]
        if not isinstance(entry,(list,tuple)) or len(entry)!=2 or not all(valid_box(b) for b in entry):
            return 0
        b,area = entry
        if not (area[0]<=b[0]<b[2]<=area[2] and area[1]<=b[1]<b[3]<=area[3]):
            return 0
        if not _protected(q) and not _protected(orig):
            pending.append((q,b,area))
    for q,b,area in pending:
        _apply(q,list(area),list(b),'math_expression')
    return len(pending)
