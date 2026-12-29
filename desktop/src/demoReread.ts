import type { DemoPreview, DemoProposal } from './types';

export function demoConsent(preview: DemoPreview, seen: Set<number>, consent: boolean) {
  if (!consent || !preview.preview_id || !preview.model || !preview.count ||
      !preview.sides.length || preview.sides.length !== preview.images.length ||
      !preview.sides.every(side => seen.has(side))) return null;
  return { preview_id: preview.preview_id, consent: true as const };
}

export function demoSelection(proposal: DemoProposal, ids: Set<string>, replace: boolean) {
  const selected = proposal.changes.filter(c => ids.has(c.id));
  if (proposal.compare_only || !proposal.proposal_id || !ids.size || selected.length !== ids.size ||
      selected.some(c => !c.after.trim() || c.after === c.before || ((c.before || c.confirmed) && !replace))) return null;
  return { proposal_id: proposal.proposal_id, ids: [...ids], replace };
}
