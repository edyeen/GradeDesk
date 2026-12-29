import assert from 'node:assert/strict';
import test from 'node:test';
import { connectionKey, singleModelRoute, stageModelIds, singleCandidates, initialVendor, isSingleRoute, legacyManualDraft } from '../src/modelRouting.ts';
import { analyzeMenu } from '../src/analyzeModel.ts';

test('编辑网关草稿时，原密钥不能随域名、协议或端口迁移', () => {
  const vendor = { url:'https://first.invalid/v1', key:'synthetic-1\nsynthetic-2' };
  assert.equal(connectionKey(vendor, { model:'vision' }), vendor.key);
  assert.equal(connectionKey(vendor, { url:'https://FIRST.invalid:443/v1/chat/completions' }), vendor.key);
  for (const url of ['https://second.invalid/v1','http://first.invalid','https://first.invalid:8443','https://','']) {
    assert.equal(connectionKey(vendor, { url }), '');
  }
  assert.equal(connectionKey(vendor, { url:'https://second.invalid', key:'new' }), 'new');
  assert.equal(connectionKey(vendor, { key:'' }), '');
  assert.equal(vendor.key,'synthetic-1\nsynthetic-2');
});

test('旧版手动连接只可载入空白网关，原地址与原密钥不拆分，不覆盖模型中心或已用连接', () => {
  const fields = {key:'test',url:'https://example.invalid/path/v1',model:'private-vl',
    legacy_grade:false,mode_flash_key:'',mode_relay_key:''};
  const hub = {enabled:false,vendors:{custom:{key:'',url:'https://',model:''}}};
  assert.deepEqual(legacyManualDraft(hub,fields),{key:'test',url:fields.url,model:'private-vl',protocol:'openai',enabled:true});
  assert.equal(hub.vendors.custom.key,'');
  assert.equal(legacyManualDraft({...hub,enabled:true},fields),null);
  assert.equal(legacyManualDraft(hub,{...fields,legacy_grade:true}),null);
  assert.equal(legacyManualDraft(hub,{...fields,mode_flash_key:'test'}),null);
  hub.vendors.custom.url='https://other.invalid';
  assert.equal(legacyManualDraft(hub,fields),null);
});

test('只有自定义视觉网关可用时定位到该页，主动选择后才改变原分工', () => {
  const hub = {enabled:true, active_vendor:'dashscope', preset:'custom_stages',
    analyze_override:{vendor:'dashscope', model:'old'},
    vendors:{custom:{enabled:true,model:'sample-vl'},ollama:{enabled:false,model:'vl'},
      another:{enabled:true,model:'text'}, missing:{enabled:true,model:' '}}};
  const summary = {configured:false, ready_vendors:Object.keys(hub.vendors),
    vendor_vision:{custom:true,ollama:true,another:false,missing:true}};
  assert.deepEqual(singleCandidates(hub,summary),['custom']);
  assert.equal(initialVendor(hub,summary),'custom');
  assert.equal(hub.active_vendor,'dashscope');
  const direct = singleModelRoute(hub,'custom');
  assert.ok(isSingleRoute(direct,'custom'));
  assert.ok(!isSingleRoute({...direct, analyze_override:hub.analyze_override},'custom'));
  assert.equal(initialVendor(hub,{...summary,configured:true}),'dashscope');
  hub.vendors.ollama.enabled=true;
  assert.equal(initialVendor(hub,summary),'dashscope');
  assert.deepEqual(singleCandidates(hub,summary),['custom','ollama']);
});

test('仅用启用的本机模型，保留原有各厂商和密钥，不自动启用其他服务', () => {
  const hub={enabled:true, active_vendor:'dashscope', preset:'cross_family',
    vendors:{ollama:{enabled:true,model:'installed-vl:3b',key:''}, custom:{enabled:false,key:'test'}}};
  const next=singleModelRoute(hub,'ollama');
  assert.ok(isSingleRoute(next,'ollama'));
  assert.equal(next.vendors,hub.vendors);
  assert.equal(next.vendors.ollama.key,'');
  assert.equal(next.vendors.custom.enabled,false);
});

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
