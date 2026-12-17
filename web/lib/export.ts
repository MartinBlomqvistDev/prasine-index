import { detailClaimIndex, findingFromString, loadPublishedReports, loadReportSummaries, rangeNumbers, verdictFromScore } from './parse-report'
import { AWAITING_REASSESSMENT, PUBLISHED_SLUGS, SITE_URL } from './site'

// The method version the published assessments were made with.
export const METHOD_VERSION = 2

export const DATA_LICENCE =
  "Scores and findings: Prasine Index, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Quoted claims are the companies' own words."

/** One claim of a published assessment, as the download files give it. */
export interface ClaimRecord {
  company: string
  slug: string
  sector: string
  method_version: number
  assessed: string
  company_score: number
  company_finding: string
  company_score_low: number | null
  company_score_high: number | null
  claim_number: number
  counted_in_company_score: boolean
  claim_score: number
  claim_finding: string
  claim: string
  claim_shortened: boolean
  report_url: string
}

// The claim a report leaves out of its score, from the note under its table: the quoted
// claim and the score it came to.
const UNCOUNTED_TEXT = /left out of this table and of the score: “([^”]+)”/
const UNCOUNTED_SCORE = /came to (\d+)/

/**
 * Every claim of every published assessment, one record per claim, in the order of the
 * index (alphabetical by company) and of each report's table of claims. Everything comes
 * from the published reports: the table gives each claim's score and its text as the table
 * shows it, shortened where the table shortens it; the detailed claim has its full text.
 * A claim left out of the score comes from the note that states it, and the build fails
 * when that note does not parse.
 */
export function claimRecords(): ClaimRecord[] {
  const published = loadPublishedReports(PUBLISHED_SLUGS, AWAITING_REASSESSMENT)
  const sectors = Object.fromEntries(loadReportSummaries(PUBLISHED_SLUGS).map(s => [s.slug, s.sector]))
  return published
    .sort((a, b) => a.report.company.localeCompare(b.report.company, 'en'))
    .flatMap(({ slug, report }) => {
      const [low, high] = rangeNumbers(report.scoreRange) ?? [null, null]
      const company = {
        company: report.company,
        slug,
        sector: sectors[slug] ?? '',
        method_version: METHOD_VERSION,
        assessed: report.publishDate,
        company_score: report.overallScore,
        company_finding: findingFromString(report.verdict).label,
        company_score_low: low,
        company_score_high: high,
      }
      const detail = detailClaimIndex(report)
      const counted = report.claims.map((c, i) => {
        const shortened = i !== detail && /(\.{3}|…)$/.test(c.text)
        return {
          ...company,
          claim_number: c.num,
          counted_in_company_score: true,
          claim_score: c.score,
          claim_finding: verdictFromScore(c.score).label,
          claim: i === detail ? report.claim : c.text,
          claim_shortened: shortened,
          report_url: `${SITE_URL}/reports/${slug}`,
        }
      })
      const uncounted = report.uncountedOrdinals.map((n, k) => {
        const note = report.claimsNotes.filter(t => UNCOUNTED_TEXT.test(t))[k] ?? ''
        const text = note.match(UNCOUNTED_TEXT)?.[1]
        const score = note.match(UNCOUNTED_SCORE)?.[1]
        if (!text || !score) throw new Error(`${slug}: the note on claim ${n}, left out of the score, does not parse`)
        return {
          ...company,
          claim_number: n,
          counted_in_company_score: false,
          claim_score: parseInt(score),
          claim_finding: verdictFromScore(parseInt(score)).label,
          claim: text,
          claim_shortened: false,
          report_url: `${SITE_URL}/reports/${slug}`,
        }
      })
      return [...counted, ...uncounted]
    })
}

function csvCell(value: unknown): string {
  const text = value === null || value === undefined ? '' : String(value)
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

/** The claim records as CSV, with a header row and CRLF line ends (RFC 4180). */
export function claimRecordsCsv(): string {
  const rows = claimRecords()
  const columns = Object.keys(rows[0]) as (keyof ClaimRecord)[]
  const lines = [columns.join(','), ...rows.map(r => columns.map(c => csvCell(r[c])).join(','))]
  return `${lines.join('\r\n')}\r\n`
}
