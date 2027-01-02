"""合成教师卷，直接核验讲评 PDF 中的题框、文字和底图。"""
import unittest

import fitz
import numpy as np

from core.geometry import encode
from core.stat_sheet import ReportOptions, SAFE, report_pdf


def sample(n, box, answer, rate=1, **fields):
    x, y, _, _ = box
    question = dict(id=str(n), page=1, label=str(n), layout_source='math_problem',
                    confirmed=True, answer=answer, write_box=box,
                    number_bbox=[x, y, x+.04, y+.03])
    question.update(fields)
    return dict(ordinal=n, question=question, rate=rate, pending=0)


def render(pixels, items, summary=False, **options):
    stats = dict(items=items, pending=sum(i['pending'] for i in items), papers=1, complete=1,
                 average=1, mean_rate=1, bands=[(100, 1), (90, 0)])
    data, meta = report_pdf([encode(pixels)], stats, (195, 270), ReportOptions(summary=summary, **options))
    return fitz.open(stream=data, filetype='pdf'), meta


def labels(page, color):
    return [(s['text'], fitz.Rect(s['bbox'])) for block in page.get_text('dict', flags=fitz.TEXTFLAGS_TEXT)['blocks']
            for line in block['lines'] for s in line['spans'] if s['color'] == color]


BLUE, RED = 0x17458C, 0xB42323


class MathProblemReport(unittest.TestCase):
    def check_item(self, page, item, answer, rate):
        box = fitz.Rect(item['question']['write_box'])*fitz.Matrix(page.rect.width, page.rect.height)
        area = box & fitz.Rect(SAFE, SAFE, page.rect.width-SAFE, page.rect.height-SAFE)
        occupied = []
        for color, value in ((BLUE, answer), (RED, rate)):
            found = []
            for text, rect in labels(page, color):
                if not box.intersects(rect):
                    continue
                self.assertTrue(area.contains(rect), (text, area, rect))
                self.assertFalse(any(rect.intersects(r) for r in occupied), (text, rect))
                occupied.append(rect)
                found.append(text)
            self.assertEqual(''.join(found), value)
        return occupied

    def test_two_columns_keep_long_answers_and_rates_off_teaching_notes(self):
        # 每一题只有右下角能写，周围模拟教师列式、方法说明和图示。
        pixels = np.full((1350, 975, 3), 30, np.uint8)
        items = []
        for n, (x, y) in enumerate(((.025, .09), (.5, .09), (.025, .42), (.5, .42)), 1):
            box = [x, y, x+.475, y+.25]
            pixels[round((y+.08)*1350):round((y+.24)*1350),
                   round((x+.205)*975):round((x+.46)*975)] = 255
            answer = f'第{n}问：原有432.75千克；运出432.75×2/3=288.5千克；剩下432.75−288.5=144.25千克。'
            items.append(sample(n, box, answer, n/4))
        doc, meta = render(pixels, items)
        with doc:
            self.assertEqual((len(doc), meta['inline'], meta['appendix']), (1, 8, 0))
            page = doc[0]
            for item in items:
                rectangles = self.check_item(page, item, item['question']['answer'], f"{item['rate']:.1%}")
                for rect in rectangles:
                    roi = rect*fitz.Matrix(975/page.rect.width, 1350/page.rect.height)
                    self.assertTrue(np.all(pixels[int(roi.y0):int(roi.y1)+1, int(roi.x0):int(roi.x1)+1] == 255))
            lines = [s for s, _ in labels(page, BLUE)]
            self.assertEqual(sum(s.count('432.75') for s in lines), 12)
            self.assertEqual(sum(s.count('2/3') for s in lines), 4)

    def test_no_clear_region_stays_in_question_and_preserves_markers(self):
        pixels = np.full((980, 740, 3), 65, np.uint8)
        items = [sample(1, [.02, .23, .98, .35], '不能显示的答案', .5, confirmed=False),
                 sample(2, [.02, .35, .98, .46], '36×5/9=20（本）', None)]
        items[0]['pending'] = 1
        doc, meta = render(pixels, items)
        with doc:
            self.assertEqual((len(doc), meta['appendix'], meta['inline']), (1, 0, 4))
            page = doc[0]
            self.check_item(page, items[0], '未确认', '50.0%*')
            self.check_item(page, items[1], '36×5/9=20（本）', '待统计')
            self.assertTrue(page.get_drawings())
            self.assertNotIn('不能显示', page.get_text())

    def test_corner_summary_avoids_method_without_changing_scale(self):
        pixels = np.full((1080, 780, 3), 255, np.uint8)
        pixels[40:110, 20:455] = 40
        item = sample(1, [.02, .115, .98, .24], '60元', 0)
        doc, _ = render(pixels, [item], summary=True)
        with doc:
            page = doc[0]
            self.assertGreater(page.search_for('全卷汇总')[0].x0, page.rect.width*455/780)
            self.assertEqual(page.get_image_rects(page.get_images()[0][0]), [page.rect])
            self.check_item(page, item, '60元', '0.0%')

    def test_single_layer_and_last_problem_respect_safe_bounds(self):
        pixels = np.full((950, 650, 3), 255, np.uint8)
        item = sample(1, [.52, .86, .992, .999], '第二问的答案是42个。', 0)
        for answers in (False, True):
            doc, meta = render(pixels, [item], answers=answers, rates=not answers)
            with doc:
                self.assertEqual((len(doc), meta['inline']), (1, 1))
                self.check_item(doc[0], item, item['question']['answer'] if answers else '',
                                '' if answers else '0.0%')

    def test_tight_box_can_borrow_space_without_appending_or_truncating(self):
        pixels = np.full((950, 650, 3), 255, np.uint8)
        text = '先计算总数：123.4×2=246.8（千米）；再求剩余：246.8−46.8=200（千米）。'
        item = sample(1, [.2, .55, .55, .573], text, .625)
        doc, meta = render(pixels, [item])
        with doc:
            self.assertEqual((len(doc), meta['appendix'], meta['inline']), (1, 0, 2))
            page = doc[0]
            self.assertEqual(''.join(s for s, _ in labels(page, BLUE)), text)
            self.assertEqual([s for s, _ in labels(page, RED)], ['62.5%'])

    def test_unsplittable_numeric_value_is_not_silently_omitted_or_appended(self):
        pixels = np.full((950, 650, 3), 255, np.uint8)
        with self.assertRaisesRegex(ValueError, '第 1 页第 5 题'):
            render(pixels, [sample(5, [.1, .1, .4, .2], '1234567890'*25)])
