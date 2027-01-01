"""自编中英文巩固题。核对实际 PDF、题框与独立项目，不读取现有作业。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import cv2
import fitz

from core import engine
from core.auto_layout import auto_layout
from core.geometry import decode, encode
from core.image_store import image_bytes
from core.learning import PAPER_SIZES
from core.marks import valid_box
from core.practice_output import practice_document, practice_project
from core.project_store import load_project, write_project
from core.scan_alignment import prepare_submission
from core.teacher_layout import validate_template_layout_before_batch
from server.workflow_ops import LAYOUT_ENGINE_VERSION


def exercise(i):
    return dict(subject='英语', domain='语法', skill='动词形式', type='单项选择题',
                prompt=f'练习 {i}　Choose a word for (     ).\nA. run    B. runs\nC. ran    D. running',
                answer=f'Key{i}B', explanation=f'解析内容{i}，注意第三人称单数。')


def contents(doc):
    return ''.join(''.join(p.get_text() for p in doc).split())


def page_box(page, box):
    return fitz.Rect(*(n*scale for n, scale in zip(box, (page.rect.width, page.rect.height)*2)))


class PracticeOutputTests(TestCase):
    def setUp(self):
        self.enterContext(patch('core.engine.call_model', side_effect=AssertionError('只允许离线排版')))

    def test_both_editions_keep_prompts_and_only_teacher_gets_key(self):
        items = [exercise(1), dict(exercise(2), type='应用题', prompt='请计算 45 × 2 − 6 ÷ 3。')]
        before = deepcopy(items)
        for paper, size in PAPER_SIZES.items():
            for teacher in (False, True):
                with self.subTest(paper=paper, teacher=teacher):
                    data, count = practice_document(items, paper, teacher=teacher)
                    with fitz.open(stream=data, filetype='pdf') as doc:
                        self.assertEqual(len(doc), count)
                        all_text = contents(doc)
                        for page in doc:
                            self.assertIn('教师版' if teacher else '学生版', page.get_text())
                            for actual, mm in zip((page.rect.width, page.rect.height), size):
                                self.assertAlmostEqual(actual*25.4/72, mm, places=3)
                        self.assertIn('A. run    B. runs', doc[0].get_text())
                        self.assertIn('(     )', doc[0].get_text())
                        self.assertEqual('姓名' in all_text, not teacher)
                        self.assertEqual('参考答案与解析' in all_text, teacher)
                        for item in items:
                            self.assertIn(''.join(item['prompt'].split()), all_text)
                            self.assertEqual(item['answer'] in all_text, teacher)
                            self.assertEqual(item['explanation'] in all_text, teacher)
        self.assertEqual(before, items)

    def test_long_work_has_no_lost_lines_clipping_or_print_on_writing_area(self):
        sample = dict(exercise(1), type='简答题',
                      prompt='开头材料\n' + ''.join(f'语段{i:03d}的关键词和细节。' for i in range(180))
                             + '\nA. ' + 'Z'*210 + '\nB. 题面末尾',
                      answer='答案开头' + '回答过程。'*85 + '答案末尾',
                      explanation='解析开头' + '逐句对照上下文，梳理相关证据。'*195 + '解析末尾')
        for teacher in (False, True):
            data, count = practice_document([sample], '16K', teacher)
            self.assertGreater(count, 1)
            with fitz.open(stream=data, filetype='pdf') as doc:
                self.assertEqual(count, len(doc))
                # 跨页换行可能在词中插入页眉页脚。去掉页饰后比对完整正文。
                body = ''.join(span['text'] for page in doc for block in page.get_text('dict')['blocks']
                               for line in block.get('lines', []) for span in line['spans']
                               if abs(span['size']-11.5) < .01)
                expected = sample['prompt'] + (sample['answer']+sample['explanation'] if teacher else '')
                self.assertEqual(''.join(body.split()), ''.join(expected.split()))
                for n, page in enumerate(doc, 1):
                    self.assertIn(f'第 {n} / {count} 页', page.get_text())
                    self.assertIn('01', page.get_text())
                    if n < count:
                        self.assertIn('续下页', page.get_text())
                    for word in page.get_text('words'):
                        self.assertTrue((page.rect + (24, 15, -24, -15)).contains(fitz.Rect(word[:4])), word)
                    self.assertGreater(len(page.get_pixmap().samples), 0)
                if not teacher:
                    q, = practice_project([sample], '16K')['questions']
                    self.assertEqual(q['page'], count)
                    self.assertEqual(q['prompt'], sample['prompt'])
                    self.check_placement(doc[-1], q)

    def check_placement(self, page, question):
        box = page_box(page, question['write_box'])
        number = page_box(page, question['number_bbox'])
        label = f"{int(question['label']):02d}"
        self.assertIn(label, page.get_text(clip=number + (-1,-1,1,1)))
        # PDF 浮点端点与毫米换算的坐标有极小舍入差，逐条检查横线。
        rules = [line['rect'] for line in page.get_drawings()
                 if line['rect'].width > box.width*.95 and box.y0 <= line['rect'].y0 < box.y1]
        self.assertEqual(len(rules), 4 if question['type']=='简答题' else 1)
        for rule in rules:
            self.assertTrue((box + (-.01, 0, .01, 0)).contains(rule))
            self.assertAlmostEqual(box.x0, rule.x0, places=3)
            self.assertAlmostEqual(box.x1, rule.x1, places=3)
        self.assertFalse(any(box.intersects(fitz.Rect(word[:4])) for word in page.get_text('words')))
        self.assertLessEqual(page_box(page, question['prompt_bbox']).y1, box.y0)

    def test_saved_project_matches_student_pdf_and_stays_unconfirmed(self):
        items = [dict(exercise(i), type='简答题', answer='草稿'+str(i), confirmed=True,
                      learning_target={'skill':'错误字段'}, student_id='不应复制') for i in range(1, 11)]
        before = deepcopy(items)
        for paper in PAPER_SIZES:
            with self.subTest(paper=paper), TemporaryDirectory() as folder:
                data, count = practice_document(items, paper)
                self.assertGreater(count, 2)
                project = practice_project(items, paper)
                self.assertEqual(items, before)
                path = Path(folder) / 'test.gradedesk.json'
                write_project(path, project)
                saved = load_project(path)
                self.assertEqual(saved['settings']['paper'], list(PAPER_SIZES[paper]))
                self.assertEqual(saved['layout_engine_version'], LAYOUT_ENGINE_VERSION)
                self.assertEqual(saved['submissions'], [])
                self.assertEqual(saved['runs'], [])
                pages, qs = saved['blank'], saved['questions']
                self.assertEqual(len(pages), count)
                self.assertEqual(len(qs), 10)
                self.assertEqual(qs, project['questions'])
                self.assertEqual(len({q['id'] for q in qs}), len(qs))
                self.assertEqual(validate_template_layout_before_batch(saved, pages, qs), [])
                self.assertEqual(auto_layout(qs, pages)[0], qs)
                self.assertEqual([q['page'] for q in qs], sorted(q['page'] for q in qs))
                with fitz.open(stream=data, filetype='pdf') as doc:
                    for page, template in zip(doc, pages):
                        self.assertEqual(engine.page_raster(page).tobytes('png'), image_bytes(template))
                        self.assertTrue(valid_box(template['header_box']))
                        self.assertIn('姓名', page.get_text(clip=page_box(page, template['header_box'])))
                        self.assertNotIn('草稿', page.get_text())
                    for i, (q, source) in enumerate(zip(qs, items), 1):
                        self.assertEqual(q['label'], str(i))
                        self.assertFalse(q['confirmed'])
                        self.assertTrue(q['layout_confirmed'])
                        self.assertNotIn('student_id', q)
                        self.assertEqual(q['learning_target'], {k:source[k] for k in ('subject','domain','skill')})
                        self.assertEqual(q['answer'], source['answer'])
                        self.assertEqual(q['rubric'], source['explanation'])
                        self.assertEqual(q['bbox'], q['write_box'])
                        self.assertTrue(valid_box(q['write_box']))
                        self.check_placement(doc[q['page']-1], q)

    def test_anonymous_scan_registers_with_saved_geometry(self):
        project = practice_project([exercise(1), exercise(2)], 'A4')
        template, = project['blank']
        image = decode(template)
        for q in project['questions']:
            x,y,_,_ = q['write_box']
            cv2.putText(image, 'B', (int(x*image.shape[1])+14, int(y*image.shape[0])+35),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (0,0,0), 2)
        scan = dict(encode(image), pdf_mm=[210,297])
        _, reg = prepare_submission([template], dict(mapping=[1], pages=[scan]), project['questions'])[1]
        self.assertTrue(reg['alignment_checked'])

    def test_reject_bad_or_ambiguous_input(self):
        for items in ([], [exercise(1)]*11, [None], [dict(exercise(1), skill='  ')],
                      [dict(exercise(1), prompt='题面\x00丢失')], [dict(exercise(1), explanation=None)]):
            with self.assertRaises(ValueError):
                practice_project(items, 'A4')
        with self.assertRaises(ValueError):
            practice_document([exercise(1)], 'A3')
        with self.assertRaises(ValueError):
            practice_document([exercise(1)], 'A4', teacher='false')
