import { m } from 'motion/react'
import type { CSSProperties } from 'react'
import { maskLabel, splitWords } from '../game/mask'

interface Props {
  mask: string
  /** Original (unhinted) mask, so newly revealed letters can be highlighted. */
  baseMask: string
}

/** Renders the title mask as letter tiles, grouped by word so lines wrap cleanly. */
export function TitleMask({ mask, baseMask }: Props) {
  const words = splitWords(mask)
  // Start index of each word in the full mask, so letters line up with baseMask.
  const starts = words.map((_, wi) => words.slice(0, wi).reduce((n, w) => n + w.length + 1, 0))
  // Words never break, so size the tiles to fit the longest one in the column (max 36rem, minus gutters).
  const longest = Math.max(1, ...words.map((w) => w.length))
  const style = {
    '--tile': `min(var(--tile-max), calc((min(100vw, 36rem) - 3rem) / ${longest} - 0.25rem))`,
  } as CSSProperties
  return (
    <div
      className="flex max-w-full min-w-0 flex-wrap justify-center gap-x-4 gap-y-2 [--tile-max:1.75rem] sm:[--tile-max:2rem]"
      style={style}
      role="img"
      aria-label={maskLabel(mask)}
    >
      {words.map((word, wi) => {
        const start = starts[wi]
        return (
          <span key={wi} className="flex gap-1">
            {[...word].map((ch, ci) => {
              const pos = start + ci
              const blank = ch === '_'
              const isLetter = /[\p{L}\p{N}]/u.test(ch)
              const fresh = !blank && baseMask[pos] === '_'
              if (!blank && !isLetter) {
                return (
                  <span
                    key={ci}
                    className="grid h-[calc(var(--tile)*1.3)] w-[calc(var(--tile)*0.45)] place-items-end pb-1 font-display text-[calc(var(--tile)*0.65)] font-bold text-mist"
                  >
                    {ch}
                  </span>
                )
              }
              return (
                <m.span
                  key={`${ci}-${ch}`}
                  initial={fresh ? { rotateY: 90, scale: 0.6 } : false}
                  animate={{ rotateY: 0, scale: 1 }}
                  transition={{ type: 'spring', stiffness: 400, damping: 18, delay: fresh ? ci * 0.03 : 0 }}
                  className={`grid h-[calc(var(--tile)*1.3)] w-(--tile) place-items-center rounded-lg border-b-4 font-display text-[calc(var(--tile)*0.65)] font-bold uppercase ${
                    blank ? 'border-line bg-plum/70' : fresh ? 'border-sun-deep bg-sun text-ink' : 'border-line bg-plum text-cloud'
                  }`}
                >
                  {blank ? '' : ch}
                </m.span>
              )
            })}
          </span>
        )
      })}
    </div>
  )
}
