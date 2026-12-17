import { claimRecordsCsv } from '../../../lib/export'

// Built once, from the published reports, when the site is built.
export const dynamic = 'force-static'

export function GET() {
  return new Response(claimRecordsCsv(), {
    headers: {
      'Content-Type': 'text/csv; charset=utf-8',
      'Content-Disposition': 'inline; filename="prasine-index.csv"',
    },
  })
}
