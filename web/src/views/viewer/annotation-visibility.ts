export const DEFAULT_ANNOTATION_MAX_DIST = 400;

/**
 * Matches the distance fade-out curve used by KML/vector tower labels
 * (`1 - smoothstep(maxDist * 0.8, maxDist, dist)` with `< 0.02` discard).
 * Returns `1` when `maxDist <= 0` (unlimited) or inputs are non-finite.
 */
export function computeAnnotationDistanceOpacity(
  distance: number | undefined,
  maxDist: number | undefined,
): number {
  if (maxDist === undefined || !Number.isFinite(maxDist) || maxDist <= 0) return 1;
  if (distance === undefined || !Number.isFinite(distance)) return 1;
  const fadeStart = maxDist * 0.8;
  if (distance <= fadeStart) return 1;
  if (distance >= maxDist) return 0;
  const t = (distance - fadeStart) / (maxDist - fadeStart);
  const smooth = t * t * (3 - 2 * t);
  const alpha = 1 - smooth;
  return alpha < 0.02 ? 0 : Math.round(alpha * 100) / 100;
}
