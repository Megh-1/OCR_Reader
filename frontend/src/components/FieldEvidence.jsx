import { TriangleAlert } from 'lucide-react';
import { useEffect, useState } from 'react';
import { locateResultField, resultImageUrl } from '@/api';
import { FieldCrop } from '@/components/FieldCrop';
import { PageHighlight } from '@/components/PageHighlight';

const AROUND_WORDS = [0.5, 0.11]; // share of the page [width, height] shown around words found by their text, so the caption is in view

const WHY = {
  ambiguous: (n) => `This text could be in ${n} places on the page. All are marked.`,
  elsewhere: () => 'The value was found only outside this field’s box. Where it was found is marked.',
  not_found: () => 'The value could not be found on the page.',
  blank: () => 'Nothing was read for this field.',
  unavailable: () => 'The page could not be searched for this value.',
};

/**
 * What a reviewer sees for one value, the same in every review view. The server decides (GET /results/{id}/locate, or the `evidence` a
 * grouped view already carries): a crop around the recorded template box or the found words, or the whole page marked "Location uncertain".
 */
export function FieldEvidence({ resultId, fieldId, tier, evidence: given, full = false }) {
  const [fetched, setFetched] = useState(null);
  const evidence = given ?? fetched;

  useEffect(() => {
    if (given) return undefined;
    let live = true;
    setFetched(null);
    locateResultField(resultId, fieldId)
      .then((out) => live && setFetched(out))
      .catch(() => live && setFetched({ status: 'no_image', reliable: false }));
    return () => {
      live = false;
    };
  }, [resultId, fieldId, given]);

  if (!evidence) return <div className="grid h-32 place-items-center text-xs text-foreground-subtle">Finding the value on the page…</div>;
  if (evidence.status === 'no_image' || evidence.status === 'missing')
    return <div className="grid h-24 place-items-center text-xs text-foreground-subtle">No page image was saved for this document</div>;

  const sourceText =
    full && evidence.text ? (
      <p className="break-words rounded-sm border border-border bg-surface px-3 py-2 font-mono text-sm text-foreground" data-testid="source-text">
        {evidence.text}
      </p>
    ) : null;

  if (!evidence.reliable) {
    return (
      <div className="flex flex-col gap-2" data-testid="field-evidence" data-status={evidence.status}>
        <p className="flex items-start gap-2 rounded-sm border border-warning-border bg-warning-surface px-2 py-1 text-xs text-warning">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span>
            <strong>Location uncertain.</strong> {WHY[evidence.status]?.(evidence.candidates.length)}
          </span>
        </p>
        <PageHighlight resultId={resultId} fieldId={fieldId} places={evidence.candidates} full={full} />
        {sourceText}
      </div>
    );
  }

  const located = evidence.status === 'located';
  const grew = (evidence.flags ?? []).some((f) => f.startsWith('overflow') || f === 'ai_extended');
  return (
    <div className="flex flex-col gap-2" data-testid="field-evidence" data-status={evidence.status}>
      <div className="overflow-hidden rounded-sm border border-border bg-white">
        <FieldCrop src={resultImageUrl(resultId)} boxes={evidence.boxes} tier={tier} minFrac={located ? AROUND_WORDS : undefined} drawnBox={grew ? evidence.drawn_box : undefined} />
      </div>
      <EvidenceNotes evidence={evidence} grew={grew} />
      {full && (
        <>
          <div className="flex flex-wrap items-end gap-3">
            <div className="w-40 shrink-0 overflow-hidden rounded-sm border border-border">
              <FieldCrop src={resultImageUrl(resultId)} boxes={evidence.boxes} tier={tier} mode="page" />
            </div>
            <p className="min-w-40 flex-1 text-xs text-foreground-secondary">
              {located ? 'Found on the page by its text: this is the only place it appears.' : 'This field’s box on the form.'} The small page shows where it is.
            </p>
          </div>
          {sourceText}
        </>
      )}
    </div>
  );
}

const SOURCE = { label: 'Tied to its field by its printed label', template_box: 'Tied to its field by its template box' };

/** How the value was tied to its field, whether it was read past its drawn box, and whether two boxes reached the same words. */
function EvidenceNotes({ evidence, grew }) {
  const contested = (evidence.flags ?? []).includes('contested');
  if (!grew && !contested && !evidence.association_source) return null;
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-foreground-secondary" data-testid="evidence-notes">
      {evidence.association_source && <span>{SOURCE[evidence.association_source] ?? evidence.association_source}</span>}
      {grew && <span className="text-warning">Read past its drawn box (shaded)</span>}
      {contested && <span className="font-medium text-danger">Contested: another box reaches the same words</span>}
    </p>
  );
}
