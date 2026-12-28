import type { ModelHubConfig, ProviderModelSpec } from './types';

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
