/** Pure helpers for the title mask (`_` = hidden letter or digit; spaces and punctuation are kept). */

export function splitWords(mask: string): string[] {
  return mask.split(' ')
}

/** Screen-reader label, e.g. "Title, 3 words: 6, 2 and 5 letters; revealed: S·····  ·· O····", not a wall of "blank". */
export function maskLabel(mask: string): string {
  const words = splitWords(mask).filter(Boolean)
  const sizes = words.map((w) => [...w].filter((c) => c === '_' || /[\p{L}\p{N}]/u.test(c)).length)
  const list = sizes.length > 1 ? `${sizes.slice(0, -1).join(', ')} and ${sizes.at(-1)}` : String(sizes[0] ?? 0)
  const shown = [...mask].filter((c) => c !== '_' && /[\p{L}\p{N}]/u.test(c))
  const head = `Title, ${words.length} ${words.length === 1 ? 'word' : 'words'}: ${list} letters`
  return shown.length ? `${head}; revealed: ${mask.replace(/_/g, '·')}` : head
}
