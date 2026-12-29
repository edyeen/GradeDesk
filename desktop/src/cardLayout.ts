import type { CardLayoutPreview, CardLayoutProposal, NormBox } from './types';

export function canStartLayout(token: string | undefined, approved: boolean | undefined, runs: number, busy: boolean) {
  return !!token && approved === false && runs === 0 && !busy;
}

export function validPreview(preview: CardLayoutPreview) {
  return !!preview.preview_id && !!preview.images?.length &&
    preview.images.every(src => /^data:image\/(?:png|jpe?g|webp);base64,/i.test(src));
}

export function layoutConsent(token: string, preview: CardLayoutPreview, seen: Set<number>, consent: boolean) {
  if (!token || !consent || !validPreview(preview) || !preview.images.every((_, i) => seen.has(i + 1))) return null;
  return { layout_token: token, preview_id: preview.preview_id, consent: true as const };
}

function validBox(box: NormBox) {
  return Array.isArray(box) && box.length === 4 && box.every(n => Number.isFinite(n) && n >= 0 && n <= 1)
    && box[0] < box[2] && box[1] < box[3];
}

export function validProposal(proposal: CardLayoutProposal, pages: number) {
  return !!proposal.proposal_id && Array.isArray(proposal.changes) &&
    new Set(proposal.changes.map(c => c.id)).size === proposal.changes.length &&
    proposal.changes.every(c => c.id && Number.isInteger(c.page) && c.page >= 1 && c.page <= pages &&
      ['number', 'box', 'add', 'keep'].includes(c.kind) && validBox(c.write_box) &&
      (!c.old_write_box || validBox(c.old_write_box)) && (!c.old_number_bbox || validBox(c.old_number_bbox)) &&
      (!c.old_omr_boxes || c.old_omr_boxes.every(validBox)) &&
      (!c.number_bbox || validBox(c.number_bbox)) && (!c.omr_boxes || c.omr_boxes.every(validBox)));
}

export function layoutSelection(token: string, proposal: CardLayoutProposal, selected: Set<string>) {
  const ids = proposal.changes.filter(c => !c.locked && c.kind !== 'keep' && selected.has(c.id)).map(c => c.id);
  if (!token || !proposal.proposal_id || !ids.length || ids.length !== selected.size) return null;
  return { layout_token: token, proposal_id: proposal.proposal_id, ids };
}
