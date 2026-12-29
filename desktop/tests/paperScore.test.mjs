import test from 'node:test';
import assert from 'node:assert/strict';
import { placeScore, pointLabels, questionGroups, preset, switchMetric, setPoints, totalPoints, withExtraLevel, removeLevel } from '../src/paperScore.ts';

test('大题赋分覆盖各任务，小题仍可单独微调', () => {
  const items = ['一', '二·任务一', '二·任务二', '', ''].map((group, i) =>
    ({id:'P1:P1-Q3-' + (i+1), label: '1', page:1, group, points:1}));
  const groups = questionGroups(items);
  assert.deepEqual(groups,[['一',[0]],['二',[1,2]],['第3大题',[3,4]]]);
  assert.deepEqual(pointLabels(items,groups[1][1],'二'),['任务一·1','任务二·1']);
  items[4].page=2;
  assert.deepEqual(pointLabels(items,groups[2][1],'第3大题'),['第1面·1','第2面·1']);
  const points = setPoints(setPoints(items,groups[1][1],2),[2],1.25);
  assert.equal(totalPoints(points),6.25);
  assert.deepEqual(points.map(x=>x.points),[1,2,1.25,1,1]);
  assert.equal(totalPoints(items),5);
});

test('成绩坐标留纸边，等级名称和末级覆盖范围保留', () => {
  assert.deepEqual(placeScore(3,-1,[.2,.052]),[.875,.051]);
  const grades = preset('score',20);
  assert.deepEqual(grades.map(x=>x.threshold),[18,16,12,0]);
  grades[0].label = '优秀';
  const rank = switchMetric(grades,'score','rank',20);
  assert.deepEqual(rank.map(x=>x.threshold),[10,20,40,100]);
  assert.equal(rank[0].label,'优秀');
  const more = withExtraLevel(rank,'rank',20);
  assert.deepEqual(more.map(x=>x.threshold),[10,20,40,70,100]);
  assert.equal(removeLevel(more,4,'rank').at(-1).threshold,100);
  assert.equal(preset('accuracy',4,true)[0].label,'A+');
});
