/** For site-written headings only; official record titles stay as supplied. */
const minor = new Set("a an and as at but by for from if in into of on or over per the to via with without".split(" "));

export function titleCase(text: string): string {
  const words = [...text.matchAll(/[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*/gu)];
  let index = 0;
  return text.replace(/[\p{L}\p{N}]+(?:['’][\p{L}\p{N}]+)*/gu, (word, offset: number) => {
    const first = index === 0 || /[:—–]\s*$/.test(text.slice(0, offset));
    const last = index++ === words.length - 1;
    // Acronyms and deliberately mixed-case names (PFAS, McDonald, iPhone).
    if (/\p{Lu}.*\p{Lu}/u.test(word) || /^\p{Ll}.*\p{Lu}/u.test(word)) return word;
    if (!first && !last && minor.has(word.toLowerCase())) return word.toLowerCase();
    return word[0].toUpperCase() + word.slice(1);
  });
}
