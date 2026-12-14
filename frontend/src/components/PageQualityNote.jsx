import { Info, TriangleAlert } from 'lucide-react';
import { useEffect, useState } from 'react';
import { getResultPage, resultOriginalUrl } from '@/api';
import { cn } from '@/lib/utils';
import { scanWarnings } from '@/lib/pageQuality';

/**
 * What the page measurements noticed about this scan (GET /results/{id}/page). Advisory only: the thresholds behind these flags are not
 * calibrated and no field's tier depends on them. Renders nothing for a page with nothing to say.
 */
export function PageQualityNote({ resultId, className }) {
  const [page, setPage] = useState(null);

  useEffect(() => {
    let live = true;
    setPage(null);
    getResultPage(resultId)
      .then((out) => live && setPage(out))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [resultId]);

  const flags = page?.quality?.flags ?? [];
  const warnings = scanWarnings(flags);
  const turned = flags.includes('rotated_to_upright');
  if (!warnings.length && !turned) return null;

  const Icon = warnings.length ? TriangleAlert : Info;
  return (
    <div
      data-testid="page-quality-note"
      className={cn(
        'flex items-start gap-2 rounded-md border px-3 py-2 text-sm',
        warnings.length ? 'border-warning-border bg-warning-surface text-warning' : 'border-border bg-surface text-foreground-secondary',
        className,
      )}
    >
      <Icon className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
      <p>
        {warnings.length ? `Check the scan: ${warnings.join(', ')}. ` : ''}
        {turned ? 'The page was turned upright before it was read. ' : ''}
        {turned && page.has_original ? (
          <a className="underline" href={resultOriginalUrl(resultId)} target="_blank" rel="noreferrer">
            View the page as uploaded
          </a>
        ) : null}
      </p>
    </div>
  );
}
