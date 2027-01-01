import { test } from 'node:test';
import assert from 'node:assert/strict';
import { learningSource, canSuggest, firstProblem, missingPaper, previewSuggestions, vocabularyOptions } from '../src/learningSource.ts';

const row = { id:'one', group:'阅读', label:'1', kind:'单选', prompt:'选择词语 A B', page:1, domain:'', skill:'' };
const paper = {card:true, source:'paper', subject:'示例', token:'t&+', pages:2, confirmed:false,
  rows:[row, {...row, id:'two', group:'词汇', page:2}]};
const exercise = {...paper, card:false, source:'exercise', pages:0, rows:[{...row, page:0}]};

function offline(t) {
  const prior = globalThis.window;
  globalThis.window = {location:{hash:'#local=test',origin:'http://local.invalid'}};
  t.after(()=>{globalThis.window=prior;});
  const mock = t.mock.method(globalThis, 'fetch', async()=>Response.json({}));
  return () => mock.mock.calls.map(({arguments:[url, init]}) => [url.split('/api/learning/')[1], init.method ?? 'GET',
    init.body && JSON.parse(init.body)]);
}

test('首次只按批次准备，替换时带旧令牌，页码从 1 起并编码令牌', async t => {
  const calls = offline(t);
  await learningSource.prepare('batch');
  await learningSource.prepare('batch',{paths:['exam.pdf'],token:paper.token});
  await learningSource.page(paper.token,1);
  assert.deepEqual(calls(),[
    ['source/prepare','POST',{batch_id:'batch'}],
    ['source/prepare','POST',{batch_id:'batch',paths:['exam.pdf'],token:paper.token}],
    ['source/page?token=t%26%2B&page=1','GET',undefined],
  ]);
});

test('缺卷、已作答试题、未同意不请求 AI，普通练习与无学生信息原卷只发令牌和同意标志', async t => {
  const calls=offline(t);
  for (const s of [{...paper,source:'none'}, {...paper,pages:0}, {...paper,source:'student'}]) {
    assert.ok(!canSuggest(s));
    await assert.rejects(learningSource.suggest(s,true));
  }
  for(const consent of [false,undefined,'true',1]) await assert.rejects(learningSource.suggest(paper,consent));
  assert.deepEqual(calls(),[]);
  for (const s of [paper,exercise]) await learningSource.suggest(s,true);
  await learningSource.suggest({...paper,source:'import'},true,'clean');
  const plain = ['source/suggest','POST',{token:paper.token,consent:true}];
  assert.deepEqual(calls(),[plain,['source/suggest','POST',{token:paper.token,consent:true,
    prompts:exercise.rows.map(({id,prompt})=>({id,prompt}))}],plain]);
});

test('补传卷须单独核实来源，本机核对和学生卷不发送，来源确认不能代替发送同意',async t=>{
  const calls=offline(t);
  const imported={...paper,source:'import'};
  const student={...paper,source:'student'};
  for (const s of [exercise,paper,imported,student]) {
    assert.equal(canSuggest(s,'local'),false);
    await assert.rejects(learningSource.suggest(s,true,'local'));
    await assert.rejects(learningSource.suggest(s,false,'clean'));
  }
  await assert.rejects(learningSource.suggest(imported,true));
  await assert.rejects(learningSource.suggest(imported,true,'unknown'));
  await assert.rejects(learningSource.suggest(student,true,'clean'));
  assert.deepEqual(calls(),[]);
});

test('标签只按确切领域复用，去重不并近义词，不改变手输内容也不随请求发出',async t=>{
  const calls=offline(t);
  const vocabulary=[
    {domain:'阅读',skill:'主旨'}, {domain:' 阅读 ',skill:' 主旨 '}, {domain:'阅读',skill:'概括主旨'},
    {domain:'写作',skill:'审题'}, {domain:'写作',skill:''}, {domain:' ',skill:'其他'},
  ];
  assert.equal(vocabularyOptions(undefined).size,0);
  const options=vocabularyOptions(vocabulary);
  assert.deepEqual([...options.keys()],['阅读','写作']);
  assert.deepEqual([...options.get('阅读')],['主旨','概括主旨']);
  assert.deepEqual([...options.get('写作')],['审题']);
  const current={...paper,vocabulary,rows:[{...row,domain:'新领域',skill:'自填'},paper.rows[1]]};
  const preview=previewSuggestions(current,paper,new Map([['one',new Set(['skill'])]]));
  assert.deepEqual(preview.vocabulary,vocabulary);
  assert.deepEqual(preview.rows,current.rows);
  await learningSource.suggest(current,true);
  await learningSource.confirm(preview,true);
  assert.deepEqual(calls(),[
    ['source/suggest','POST',{token:paper.token,consent:true}],
    ['source/confirm','POST',{token:paper.token,rows:current.rows,confirmed:true}],
  ]);
});

test('按 ID 匹配同号题，保留手改页码、手动清空的题干和成对考点，拒绝换题', () => {
  const next={...paper,token:'new',confirmed:true,rows:paper.rows.map(r=>({...r,page:2,prompt:'建议'+r.id,domain:'D',skill:'S'})).reverse()};
  const current={...paper,rows:[{...row,prompt:''}, {...paper.rows[1],domain:'手改',skill:'考点'}]};
  const edits = new Map([['one',new Set(['page','prompt'])],['two',new Set(['domain'])]]);
  const preview=previewSuggestions(current,next,edits);
  assert.equal(preview.confirmed,false);
  assert.equal(preview.token,'new');
  assert.deepEqual(preview.rows[0],{...row,prompt:'',domain:'D',skill:'S'});
  assert.deepEqual(preview.rows[1],{...current.rows[1],prompt:'建议two'});
  assert.throws(()=>previewSuggestions(current,{...next,rows:[row,row]},edits));
  assert.throws(()=>previewSuggestions(current,{...next,source:'student'},edits));
});

test('指出分组题号及缺漏，能力可全空，普通练习不强求页码，保存须明确确认',async t=>{
  const calls=offline(t);
  assert.equal(firstProblem(exercise),null);
  assert.ok(missingPaper({...paper,source:'none'}));
  for (const patch of [{page:0},{page:3},{page:1.5},{prompt:' '},{skill:'单项'},{domain:'单项'}]) {
    const s={...paper,rows:[row,{...paper.rows[1],...patch}]};
    assert.match(firstProblem(s).message,/词汇·1/);
    await assert.rejects(learningSource.confirm(s,true));
  }
  await assert.rejects(learningSource.confirm(paper,false));
  assert.deepEqual(calls(),[]);
  await learningSource.confirm({...paper,rows:paper.rows.map(r=>({...r,answer:'不提交',score:99}))},true);
  assert.deepEqual(calls(),[['source/confirm','POST',{token:paper.token,rows:paper.rows,confirmed:true}]]);
});

test('普通标注使用已脱敏的编辑文本，不向服务提交成绩和答案',async t=>{
  const calls=offline(t);
  await learningSource.suggest({...exercise,rows:[{...row,prompt:'编辑后的试题',answer:'B',name:'隐私'}]},true);
  assert.deepEqual(calls(),[['source/suggest','POST',{token:paper.token,consent:true,
    prompts:[{id:row.id,prompt:'编辑后的试题'}]}]]);
});

test('答题卡拒绝跳过确认，已确认仅附确认令牌，普通练习保留快捷归档',async t=>{
  const calls=offline(t);
  const archive=s=>learningSource.archive('b','示例','2026-01-01',s);
  await assert.rejects(archive(paper));
  await assert.rejects(archive({...paper,confirmed:true,source:'none'}));
  await archive({...paper,confirmed:true});
  await archive(exercise);
  const body={batch_id:'b',name:'示例',day:'2026-01-01'};
  assert.deepEqual(calls(),[['archive','POST',{...body,source_token:paper.token}],['archive','POST',body]]);
});
