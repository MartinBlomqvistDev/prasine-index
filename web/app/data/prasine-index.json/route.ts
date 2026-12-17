import { DATA_LICENCE, METHOD_VERSION, claimRecords } from '../../../lib/export'
import { SITE_URL } from '../../../lib/site'

// Built once, from the published reports, when the site is built.
export const dynamic = 'force-static'

export function GET() {
  return Response.json({
    name: 'Prasine Index: published assessments, one record per claim',
    method_version: METHOD_VERSION,
    licence: DATA_LICENCE,
    methodology: `${SITE_URL}/methodology`,
    corrections: `${SITE_URL}/corrections`,
    claims: claimRecords(),
  })
}
