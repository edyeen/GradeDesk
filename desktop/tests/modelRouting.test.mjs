import assert from 'node:assert/strict';
import test from 'node:test';
import { singleModelRoute, stageModelIds } from '../src/modelRouting.ts';
import { analyzeMenu } from '../src/analyzeModel.ts';

test('using only a relay switches off pinned stages without erasing them', () => {
  const hub = {
    enabled: false, active_vendor: 'openai', preset: 'custom_stages',
    analyze_override: { vendor: 'openai', model: 'old' },
    vendors: { custom: { model: 'vision', enabled: true }, openai: { model: 'old' } },
    stages: { primary: { vendor: 'dashscope', model: 'old' }, review: { vendor: 'custom' } },
  };
  const route = singleModelRoute(hub, 'custom');
  assert.equal(route.enabled, true);
  assert.equal(route.active_vendor, 'custom');
  assert.equal(route.preset, 'single_direct');
  assert.equal(route.analyze_override, undefined);
  assert.deepEqual(route.stages, hub.stages);
  assert.deepEqual(route.vendors, hub.vendors);
  assert.equal(hub.preset, 'custom_stages');
});

const menuState = {
  model_configured: true,
  route_summary: {
    analyze_label: '甲 · vision', analyze_default_label: '甲 · vision',
    analyze_choices: [
      { vendor: 'a', model: 'vision', label: '甲 · vision' },
      { vendor: 'b', model: 'vision', label: '乙 · vision' },
    ],
    resolved_stages: { analyze: { vendor_id: 'a', model: 'vision', ready: true, vision: true } },
  },
};

test('拆题下拉不重复默认项，同名模型按厂商区分，未切换或未知选项不提交', () => {
  const menu = analyzeMenu(menuState);
  assert.equal(menu.base, '甲 · vision');
  assert.deepEqual(menu.entries.map(e => e.label), ['乙 · vision']);
  assert.equal(menu.change(menu.current), null);
  assert.equal(menu.change('unknown'), null);
  assert.deepEqual(menu.change(menu.entries[0].value), { vendor: 'b', model: 'vision' });
});

test('单独指定后可恢复跟随设置，失效项不静默换用其他模型', () => {
  const override = { vendor: 'b', model: 'vision' };
  const summary = { ...menuState.route_summary, analyze_override: override, analyze_label: '乙 · vision' };
  const menu = analyzeMenu({ route_summary: summary });
  assert.equal(menu.current, menu.entries[0].value);
  assert.equal(menu.entries.length, 1);
  assert.match(menu.base, /跟随设置.*甲/);
  assert.deepEqual(menu.change(''), { reset: true });
  const stale = analyzeMenu({ route_summary: { ...summary, analyze_choices: [],
    resolved_stages: { analyze: { ready: false, vision: true } } } });
  assert.equal(stale.ready, false);
  assert.equal(stale.entries[0].value, menu.current);
  assert.deepEqual(stale.change(''), { reset: true });
});

test('按拆题槽位检查视觉和连接，兼容旧版路由不主动迁移', () => {
  assert.equal(analyzeMenu({ ...menuState, model_configured: false }).ready, true);
  const legacy = analyzeMenu({ model_configured: true, route_summary: { analyze_label: '旧连接' } });
  assert.equal(legacy.base, '旧连接');
  assert.deepEqual(legacy.entries, []);
  assert.equal(legacy.change(''), null);
  assert.equal(analyzeMenu({ model_configured: false }).ready, false);
});

test('the stage picker offers discovered gateway models without duplicating curated ones', () => {
  assert.deepEqual(stageModelIds([], ['relay-vision', 'other'], true), ['relay-vision', 'other']);
  const models = [{ id: 'text', vision: false }, { id: 'vision', vision: true }];
  assert.deepEqual(stageModelIds(models, ['vision', 'text', 'extra'], true), ['vision', 'extra']);
  assert.deepEqual(stageModelIds(models, ['vision', 'text', 'extra'], false), ['text', 'vision', 'extra']);
});
