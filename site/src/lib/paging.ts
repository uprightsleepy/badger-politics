/** Shared page sizes are available to both getStaticPaths and page frontmatter. */
export const PER_PAGE = 50;
/** List URLs remain valid as smaller pages extend the page range.
 * Immutable detail URLs identify the records themselves. */
export const FEDERAL_VOTES_PER_PAGE = 50;

export const pageCount = (total: number, perPage = PER_PAGE): number =>
  Math.max(1, Math.ceil(total / perPage));

/** 1-based bounds of the rows a page shows: "Showing 201-400 of 1,234". */
export const pageBounds = (page: number, total: number, perPage = PER_PAGE) => ({
  first: total === 0 ? 0 : (page - 1) * perPage + 1,
  last: Math.min(page * perPage, total),
});

/** Start with the newest regular session in the available collection. */
export const preferRegularSession = <T extends { id: string }>(sessions: readonly T[]): T[] => {
  const regular = sessions.filter(s => /^\d{4}$/.test(s.id)).sort((a, b) => b.id.localeCompare(a.id))[0];
  return regular ? [regular, ...sessions.filter(s => s !== regular)] : [...sessions];
};

/** First page containing each year, in the same order as the vote counts. */
export const yearPageStarts = (
  counts: readonly { year: string; n: number }[],
  perPage = PER_PAGE,
): { year: string; page: number }[] => {
  let counted = 0;
  return counts.map(({ year, n }) => {
    const page = Math.floor(counted / perPage) + 1;
    counted += n;
    return { year, page };
  });
};
