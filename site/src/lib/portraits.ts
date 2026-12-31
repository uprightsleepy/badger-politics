import PORTRAITS from "../data/portraits.json" with { type: "json" };

const portraits: Record<string, { src: string }> = PORTRAITS;

/** Match the attributed source exactly; a changed URL must never reuse another portrait. */
export const portraitSrc = (source: string | null | undefined) =>
  source ? portraits[source]?.src ?? source : source;
