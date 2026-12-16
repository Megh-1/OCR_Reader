import { cn } from '@/lib/utils';
import { resultImageUrl } from '@/api';

/**
 * The whole stored page, with every place a value might have been read from marked on it, all alike: when the place is uncertain none is
 * singled out. The page is scaled to fit, so every mark is visible without scrolling.
 */
export function PageHighlight({ resultId, fieldId, places = [], full = false }) {
  const boxes = places.flat();
  return (
    <div className="flex flex-col items-center gap-1">
      <div className="relative inline-block max-w-full rounded-sm border border-border bg-white" data-testid="page-highlight">
        <img
          src={resultImageUrl(resultId)}
          alt={`The page field ${fieldId} was read from`}
          className={cn('block w-auto max-w-full', full ? 'max-h-[70vh]' : 'max-h-56')}
        />
        {boxes.map(([x0, y0, x1, y1], i) => (
          <span
            key={i}
            data-testid="source-box"
            className="pointer-events-none absolute rounded-sm border-2 border-dashed border-warning-solid bg-warning-solid/20"
            style={{ left: `${x0 * 100 - 0.3}%`, top: `${y0 * 100 - 0.2}%`, width: `${(x1 - x0) * 100 + 0.6}%`, height: `${(y1 - y0) * 100 + 0.4}%` }}
          />
        ))}
      </div>
      <a className="text-xs text-foreground-secondary underline" href={resultImageUrl(resultId)} target="_blank" rel="noreferrer">
        Open the page full size
      </a>
    </div>
  );
}
