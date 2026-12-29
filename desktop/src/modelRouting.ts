import type { HubVendorConfig, ModelFields, ModelHubConfig, ProviderModelSpec, RouteSummary } from './types';

// 新地址只保留同源凭据。旧配置整组载入时，地址和用户明确选择的 Key 一起生效。
export function connectionKey(cur: HubVendorConfig, patch: Partial<HubVendorConfig>) {
  if (patch.key !== undefined) return patch.key;
  if (patch.url === undefined || patch.url === cur.url || !cur.key) return cur.key;
  try {
    const before = new URL(cur.url);
    const after = new URL(patch.url);
    if (['https:', 'http:'].includes(after.protocol) && !after.username && !after.password &&
        !patch.url.includes('\\') && before.origin === after.origin) return cur.key;
  } catch {
    // 编辑中的不完整地址尚无法确定接收方。
  }
  return '';
}

// 经典版填了高级连接但没勾选手动组合时，保留原地址与原密钥的配对，供用户主动载入草稿。
export function legacyManualDraft(hub: ModelHubConfig, fields: ModelFields) {
  const custom = hub.vendors.custom;
  if (hub.enabled || fields.legacy_grade || fields.mode_flash_key.trim() || fields.mode_relay_key.trim() ||
      !fields.url.trim() || !fields.key.trim() || !fields.model.trim() ||
      !custom || custom.key.trim() || custom.model.trim() || (custom.url.trim() && custom.url.trim() !== 'https://')) {
    return null;
  }
  return { ...custom, enabled: true, protocol: 'openai' as const,
    url: fields.url.trim(), model: fields.model.trim(), key: fields.key };
}

export function singleCandidates(hub: ModelHubConfig, summary: RouteSummary) {
  return summary.ready_vendors.filter(id => {
    const vendor = hub.vendors[id];
    return vendor?.enabled && vendor.model.trim() && summary.vendor_vision?.[id] === true;
  });
}

// 只定位到可修复当前配置的那一页，绝不因打开弹窗而替换拆题指定或多模型分工。
export function initialVendor(hub: ModelHubConfig, summary: RouteSummary) {
  const options = singleCandidates(hub, summary);
  return !summary.configured && options.length === 1 ? options[0] : hub.active_vendor;
}

export function isSingleRoute(hub: ModelHubConfig, id: string) {
  return hub.enabled && hub.preset === 'single_direct' && hub.active_vendor === id && !hub.analyze_override;
}

// Switching presets leaves the user's custom stage assignments available for later.
export function singleModelRoute(hub: ModelHubConfig, vendorId: string): ModelHubConfig {
  return { ...hub, enabled: true, preset: 'single_direct', active_vendor: vendorId, analyze_override: undefined };
}

export function stageModelIds(curated: ProviderModelSpec[], discovered: string[], needsVision: boolean) {
  const known = new Set(curated.map((model) => model.id));
  return [
    ...curated.filter((model) => !needsVision || model.vision).map((model) => model.id),
    ...discovered.filter((id) => !known.has(id)),
  ];
}
