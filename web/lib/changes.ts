import { readFileSync } from 'fs'
import { join } from 'path'
import { verdictFromScore, type ParsedReport } from './parse-report'
import {
  PUBLISHED_ON,
  VERSION_1_SCORES,
  VERSION_2_SCORES,
  VERSION_3_CHANGES,
  VERSION_3_ON,
  VERSION_3_REPLY_BY,
  WITHDRAWN_ON,
  WITHDRAWN_REASONS,
} from './site'

// The results file of the repeat runs, and the date they were made.
const REPEAT_RUNS_FILE = 'repeat-runs-2026-12-11.md'
const REPEAT_RUNS_ON = '11 December 2026'
const SOURCE_CREDITS_ON = '10 December 2026'
const REPLY_BY = '20 November 2026'
const REPLY_CHECKED_ON = '10 December 2026'

// Changes to the quotations of particular reports on SOURCE_CREDITS_ON, as the
// corrections log gives them.
const QUOTATION_FIXES: Record<string, string> = {
  'bp-plc': 'In quoted claims, footnote markers are set as superscripts.',
  'enel-spa':
    "In quoted claims, hyphens and spaces carried over from the layout of the company's PDF report were removed.",
}

// Companies sent their assessment through a contact form rather than by email.
const SENT_BY_FORM: Record<string, string> = {
  'ryanair-holdings-plc': 'through its investor relations contact form',
}

export interface Change {
  date: string
  text: string
  // A closing sentence that links to where the change is set out: before, link, after.
  more: { before: string; label: string; href: string; after: string }
}

/** The company scores of the repeat runs, by company name as the results file gives it. */
function repeatRunScores(): Record<string, number[]> {
  const path = join(process.cwd(), '..', 'docs', REPEAT_RUNS_FILE)
  const md = readFileSync(path, 'utf-8').replace(/\r\n?/g, '\n')
  const section = md.slice(md.indexOf('## Companies'))
  const scores: Record<string, number[]> = {}
  for (const line of section.split('\n')) {
    const cells = line.split('|').map(c => c.trim())
    if (cells.length < 5 || !/\(\d+\)/.test(cells[2] ?? '')) continue
    scores[cells[1]] = [...cells[2].matchAll(/\((\d+)\)/g)].map(m => parseInt(m[1]))
  }
  return scores
}

const NUMBER_WORDS = ['No', 'One', 'Two', 'Three', 'Four', 'Five']

function listOfNumbers(values: number[]): string {
  return `${values.slice(0, -1).join(', ')} and ${values[values.length - 1]}`
}

// Said under the list, so that a reader knows how old the records are.
export const RECORDS_NOTE = 'The records are those collected for the assessment. None has been collected again since it was published.'

/**
 * The dated changes to one published assessment, newest first, built from the same facts
 * as the corrections log. The build fails when the repeat runs give no result for the
 * company, so a company added later cannot show an incomplete log.
 */
export function changesFor(slug: string, r: ParsedReport): Change[] {
  const sent = `The assessment was sent to the company on the day of publication, with an invitation to reply by ${VERSION_3_REPLY_BY}.`
  const version2 = VERSION_2_SCORES[slug]
  if (version2 === undefined) {
    return [
      {
        date: VERSION_3_ON,
        text: `First assessment of the company, published with version 3 of the method. ${sent}`,
        more: { before: 'The ', label: 'corrections log', href: '/corrections#new-companies', after: ' describes how it was checked.' },
      },
    ]
  }

  const change = VERSION_3_CHANGES[slug]
  if (!change) throw new Error(`No version 3 change for ${r.company} in lib/site.ts`)
  const changes: Change[] = [
    {
      date: VERSION_3_ON,
      text: `Assessed again with version 3 of the method. Version 2 scores are given in brackets. ${change} ${sent}`,
      more: { before: 'The ', label: 'corrections log', href: '/corrections#version-3', after: ' sets out what changed in version 3.' },
    },
  ]

  const runs = repeatRunScores()[r.company]
  if (!runs || runs.length !== 5) throw new Error(`No repeat runs for ${r.company} in docs/${REPEAT_RUNS_FILE}`)
  const published = verdictFromScore(version2).label
  const bands = runs.map(s => verdictFromScore(s).label)
  const others = [...new Set(bands.filter(b => b !== published))]
  const outcome =
    others.length === 0
      ? `All five were in the published band, “${published}”.`
      : `${NUMBER_WORDS[bands.filter(b => b !== published).length]} of the five were in “${others.join('” and “')}”, ${bands.filter(b => b === published).length === 1 ? 'the fifth' : 'the others'} in the published band, “${published}”.`
  changes.push({
    date: REPEAT_RUNS_ON,
    text: `Each claim was scored five more times, on the same records and with the judge's current instructions. The five runs gave company scores of ${listOfNumbers(runs)}. ${outcome} No score changed.`,
    more: { before: 'The ', label: 'corrections log', href: '/corrections#repeat-runs', after: ' gives the results for every company.' },
  })

  const credits = [
    // IKEA's version 2 report held no record from TPI.
    slug === 'ikea-group' ? '' : 'Records from TPI end with the attribution TPI asks for.',
    'LobbyMap is named with its publisher, InfluenceMap.',
    'The Science Based Targets initiative is named in full.',
    QUOTATION_FIXES[slug] ?? '',
  ].filter(Boolean)
  if (credits.length) {
    changes.push({
      date: SOURCE_CREDITS_ON,
      text: `${credits.join(' ')} No score changed.`,
      more: { before: 'The ', label: 'corrections log', href: '/corrections#source-attribution', after: ' lists these changes for every report.' },
    })
  }

  const version1 = WITHDRAWN_REASONS[slug]
    ? `The version 1 assessment of July 2026 was withdrawn on ${WITHDRAWN_ON}.`
    : VERSION_1_SCORES[slug] !== undefined
      ? `The version 1 assessment of July 2026 had a score of ${VERSION_1_SCORES[slug]}.`
      : ''
  changes.push({
    date: PUBLISHED_ON,
    text: `Published with version 2 of the method. ${version1} The assessment was sent to the company ${SENT_BY_FORM[slug] ?? 'by email'} on the day of publication, with an invitation to reply by ${REPLY_BY}. By ${REPLY_CHECKED_ON}, the company had not replied on the substance.`.replace(/\s+/g, ' '),
    more: { before: 'The ', label: 'corrections log', href: '/corrections#version-2', after: ' sets out what changed in version 2.' },
  })

  return changes
}
