import {test} from 'node:test';
import assert from 'node:assert/strict';
import {correctionKeys, practiceRequest, printRequest} from '../src/personalPractice.ts';

const target = {key:'topic', local:true, subject:'数学', skill:'分数比较', examples:[
  {verdict:'incorrect', correction_key:'a', prompt:'私有题干'},
  {verdict:'partial', correction_key:'b'},
  {verdict:'correct', correction_key:'c'},
  {verdict:'incorrect', correction_key:'a'},
  {verdict:'incorrect', correction_key:'old'},
]};

test('个人巩固仅勾选本考点本次明细可用的错题与半对，不重复', () => {
  const rows = ['c','a','b','other'].map(correction_key=>({correction_key}));
  assert.deepEqual(correctionKeys(target,rows),['a','b']);
  assert.deepEqual(correctionKeys(target,[]),[]);
});

test('不得自动从本机切换到 AI，也不在请求中附带历史作业', () => {
  assert.throws(()=>practiceRequest('c','s',target,3,'',false,false));
  assert.throws(()=>practiceRequest('c','s',{...target,local:false},3,'',true,false));
  assert.throws(()=>practiceRequest('c','',target,3,'',true,false));
  assert.deepEqual(practiceRequest('c','s',target,5,'初中',false,true),
    {class_id:'c', student_id:'s', key:'topic', count:5,level:'初中',local:false,consent:true});
  assert.equal(practiceRequest('c','s',target,3,'',true,false).consent,false);
});

test('草稿仅发送教师核对的四个文本字段，禁止导出缺项和未确认的题', () => {
  const item = {type:'计算',prompt:'一加一等于多少',answer:'2',explanation:'合并计数',private:'不保留'};
  const save = (confirmed, row) => printRequest('c','s',target.key,{token:'t',items:[row]},'16K','project','x.gradedesk.json',confirmed);
  assert.throws(()=>save(false,item));
  assert.throws(()=>save(true,{...item,explanation:' '}));
  const req = save(true,item);
  assert.equal(req.token,'t');
  assert.equal(req.paper,'16K');
  assert.equal(req.items[0].private,undefined);
  assert.deepEqual(req.items[0].answer,'2');
});
