/** A common zero-based scale; signed or invalid figures stay text-only. */
export const moneyBarWidths = (values: number[], maximum = Math.max(0, ...values)): number[] | null => {
  if (!values.length || !Number.isFinite(maximum) || maximum <= 0
    || values.some(value => !Number.isFinite(value) || value < 0 || value > maximum)) return null;
  return values.map(value => value / maximum * 100);
};

/** A pie must account for the whole; tolerate only floating-point summation noise. */
export const moneyDonutSegments = (values: number[], total: number) => {
  const shares = moneyBarWidths(values, total);
  if (!shares || Math.abs(shares.reduce((sum, share) => sum + share, 0) - 100) > 1e-8) return null;
  let offset = 0;
  return shares.map(share => {
    const segment = { share, offset };
    offset += share;
    return segment;
  });
};
