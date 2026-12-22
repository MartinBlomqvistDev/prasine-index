import { findingFromString, loadReportSummaries, verdictFromScore } from '../../lib/parse-report'
import {
  PUBLISHED_ON,
  openGraphFor,
  PUBLISHED_SLUGS,
  VERSION_1_SCORES,
  VERSION_2_SCORES,
  VERSION_3_ON,
  VERSION_3_REPLY_BY,
  WITHDRAWN_ON,
  WITHDRAWN_REASONS,
} from '../../lib/site'

export const metadata = {
  title: 'Corrections | Prasine Index',
  description: 'Corrections to assessments published on Prasine Index.',
  alternates: { canonical: '/corrections' },
  openGraph: openGraphFor(
    'Corrections | Prasine Index',
    'Corrections to assessments published on Prasine Index.',
    '/corrections',
  ),
}

export default function CorrectionsPage() {
  const summaries = loadReportSummaries(PUBLISHED_SLUGS).sort((a, b) =>
    a.company.localeCompare(b.company, 'en'),
  )
  const eight = summaries.filter(s => s.slug in VERSION_2_SCORES)
  const added = summaries.filter(s => !(s.slug in VERSION_2_SCORES))

  return (
    <>
      <nav className="nav">
        <div className="nav-inner">
          <div className="nav-logo">
            <a href="/"><span>P</span>rasine Index</a>
          </div>
          <div className="nav-links">
            <a href="/methodology" className="nav-link">Methodology</a>
            <a href="/about" className="nav-link">About</a>
            <a href="/#apply" className="nav-btn">Request an assessment</a>
          </div>
        </div>
      </nav>

      <main className="doc-container" style={{ padding: '48px 24px 96px' }}>
        <h1 className="report-company" style={{ marginBottom: '0.5rem' }}>Corrections</h1>
        <p style={{ color: 'var(--muted)', fontSize: 15, marginBottom: '3rem', lineHeight: 1.6 }}>
          Corrections to assessments published on Prasine Index, newest first.
        </p>

        <div className="report-body">
          <h2 id="version-3">{VERSION_3_ON}: the eight assessments made again with version 3</h2>
          <p>
            The same 49 claims were assessed again. The rules for the bands and the company score
            are those of version 2. Four things changed:
          </p>
          <ul>
            <li>
              Every score is now the median of five runs. In version 2 it was a single run.
            </li>
            <li>
              Claude Opus 5.6 scores the claims, with the instructions already used in the repeat
              runs of 11 December 2026. Version 2 used Claude Opus 5.5 and earlier instructions.
            </li>
            <li>
              The sources were read again on 21 December 2026. Language-model agents then compared
              the records with the companies&apos; own documents. A second set of agents checked
              each proposed correction before it was made, and the corrected claims were scored
              again. The corrections went in both directions.
            </li>
            <li>
              The Transition Pathway Initiative (TPI) was left out while Prasine clarifies the
              terms for using its data. In version 2 some of its assessments counted in the
              companies&apos; favour.
            </li>
          </ul>
          <p>
            Of the 49 claims, 38 are in the same band as before. Five moved to a less favourable
            band and six to a more favourable one. For most of them the records are the same and
            the new runs weigh them differently.
          </p>
          <table className="dimension-table text-table" style={{ margin: '1.25rem 0' }}>
            <thead>
              <tr><th>Company</th><th>Version 2</th><th>Version 3</th><th>Finding</th></tr>
            </thead>
            <tbody>
              {eight.map(({ company, slug, score, verdict }) => {
                const before = verdictFromScore(VERSION_2_SCORES[slug]).label
                const now = findingFromString(verdict).label
                return (
                  <tr key={slug}>
                    <td><a href={`/reports/${slug}`}>{company}</a></td>
                    <td>{VERSION_2_SCORES[slug]}</td>
                    <td>{score}</td>
                    <td>{now}{before !== now && ` (was ${before})`}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          <p>
            For H&amp;M, &Oslash;rsted and Ryanair, one claim decides the finding. A company score
            never falls below the band of its highest-scoring claim. Without that rule the scores
            would be 27, 24 and 55.
          </p>
          <p>
            Each company was sent its new assessment on {VERSION_3_ON} and invited to reply by{' '}
            {VERSION_3_REPLY_BY}. The assessments are kept in the repository as{' '}
            <a href="https://github.com/MartinBlomqvistDev/prasine-index/releases/tag/v3.0.0" target="_blank" rel="noopener">release v3.0.0</a>.
          </p>

          <h2 id="new-companies">{VERSION_3_ON}: SAS and Volvo Cars added</h2>
          <p>Two companies were assessed for the first time, with version 3.</p>
          <table className="dimension-table text-table" style={{ margin: '1.25rem 0' }}>
            <thead>
              <tr><th>Company</th><th>Claims</th><th>Score</th><th>Finding</th></tr>
            </thead>
            <tbody>
              {added.map(({ company, slug, claimCount, score, verdict }) => (
                <tr key={slug}>
                  <td><a href={`/reports/${slug}`}>{company}</a></td>
                  <td>{claimCount}</td>
                  <td>{score}</td>
                  <td>{findingFromString(verdict).label}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p>
            SAS&apos;s claims come from its corporate website. Volvo Cars&apos; come from its
            Annual and Sustainability Report 2025. One claim decides the finding for Volvo Cars;
            without the rule described above its score would be 34.
          </p>
          <p>
            Both reports were checked against their sources before publication. The check found
            that the records left out facts from the companies&apos; annual reports. The records
            were corrected, and four of SAS&apos;s claims and two of Volvo Cars&apos; were scored
            again. The published scores are from the second scoring.
          </p>
          <p>
            Both companies were sent their assessments on {VERSION_3_ON} and invited to reply by{' '}
            {VERSION_3_REPLY_BY}.
          </p>

          <h2 id="repeat-runs">11 December 2026: repeat runs</h2>
          <p>
            Every claim in the published assessments was scored five more times, on the same
            records and with the judge&apos;s current instructions. Enel, H&amp;M, &Oslash;rsted
            and Ryanair were each in two bands; their published bands were the lower ones. No
            score changed. The scores of all 245 runs are in the{' '}
            <a href="https://github.com/MartinBlomqvistDev/prasine-index/blob/main/docs/repeat-runs-2026-12-11.md" target="_blank" rel="noopener">repository</a>.
          </p>

          <h2 id="right-of-reply">10 December 2026: right of reply</h2>
          <p>
            Each of the eight companies was sent its version 2 assessment on {PUBLISHED_ON}, the day of
            publication, by email or, for Ryanair, through its investor relations contact form,
            and invited to reply by 20 November 2026. By 10 December 2026, no company had replied
            on the substance. A reply received later will be published here.
          </p>

          <h2 id="source-attribution">10 December 2026: source credits and quotations</h2>
          <p>Four changes to the text of the published assessments. No score changed.</p>
          <ul>
            <li>
              Every record from TPI ends with the attribution TPI asks for: “Data sourced from TPI
              Global Climate Transition Centre at the London School of Economics and Political
              Science, provided by LSEG, TPI&apos;s Data Partner.”
            </li>
            <li>LobbyMap is named with its publisher, InfluenceMap.</li>
            <li>The Science Based Targets initiative is named in full.</li>
            <li>
              In quoted claims by BP, footnote markers are set as superscripts. In quoted claims
              by Enel, hyphens and spaces carried over from the layout of the company&apos;s PDF
              report were removed.
            </li>
          </ul>

          <h2 id="version-2">{PUBLISHED_ON}: all eight assessments republished</h2>
          <p>
            The eight assessments were replaced by new ones made with version 2 of the method,
            kept in the repository as{' '}
            <a href="https://github.com/MartinBlomqvistDev/prasine-index/releases/tag/v2.0.0" target="_blank" rel="noopener">release v2.0.0</a>.
            BP, Glencore and Ryanair, withdrawn on {WITHDRAWN_ON}, came back into the index. The
            main changes:
          </p>
          <ul>
            <li>
              Enforcement records were rebuilt from the official pages of the authorities and
              bodies that made the decisions. Each was checked twice against its official page,
              in two separate passes made with language-model agents, and carries a verbatim
              quotation.
            </li>
            <li>
              A score above 60 now requires a record about the claim itself, and a score above
              80 an official record that shows the claim to be false. In version 1, a single
              company-wide rating could place every claim from a company in the top band.
            </li>
            <li>
              For a climate pledge, records of new fossil fuel supply and of lobbying count as
              evidence about it, following two of the integrity criteria of the UN High-Level
              Expert Group on net-zero commitments. So do investors&apos; assessments of the
              pledge.
            </li>
            <li>A pledge stated in more than one claim counts once in the company score.</li>
            <li>
              Findings are named for what the records show, from &ldquo;Supported by
              records&rdquo; to &ldquo;Contradicted by records&rdquo;.
            </li>
            <li>Each assessment includes a company record set beside the claims.</li>
            <li>
              Each report quotes the provisions of the Unfair Commercial Practices Directive, as
              amended by Directive (EU) 2024/825, that bear on its claim, gives the date the
              directive applies from and its scope, and quotes the Commission&apos;s questions and
              answers on whether sustainability reports fall within it. No report states that a
              claim breaks a law.
            </li>
            <li>
              The claims were collected again, for most companies from other pages or reports
              than in version 1.
            </li>
            <li>Claude Opus 5.5 scored the claims; version 1 used Claude Opus 4.8.</li>
          </ul>
          <p>
            The version 2 scores rest on new rules and, for most of the companies, on claims taken
            from a different page or report. A change between the two columns reflects both.
          </p>
          <p>
            One claim in the Enel assessment was not counted: it dates zero emissions to 2024,
            which Prasine reads as a misprint for 2040. Counted, it would have set Enel&apos;s
            score at 61, &ldquo;Conflicts with records&rdquo;. The report said so under its table
            of claims.
          </p>
          <table className="dimension-table text-table" style={{ margin: '1.25rem 0' }}>
            <thead>
              <tr><th>Company</th><th>Version 1, July 2026</th><th>Version 2, 6 and 12 November 2026</th></tr>
            </thead>
            <tbody>
              {eight.map(({ company, slug }) => (
                <tr key={slug}>
                  <td>{company}</td>
                  <td>
                    {WITHDRAWN_REASONS[slug] ? 'withdrawn' : (VERSION_1_SCORES[slug] ?? 'not assessed')}
                  </td>
                  <td>
                    {VERSION_2_SCORES[slug]}, {verdictFromScore(VERSION_2_SCORES[slug]).label}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>

          <h2 id="prototypes">{PUBLISHED_ON}: prototype scores of June 2026</h2>
          <p>
            Until 29 June 2026, prasineindex.com and the project&apos;s GitHub Pages page listed
            prototype scores for 18 companies, most of them from a single claim, with labels that
            called claims greenwashing or misleading. Several rested on enforcement records that
            were wrong, among them those for Eni, KLM and TotalEnergies. None of those labels
            stands. The prototype reports were removed from the repository on {PUBLISHED_ON} and
            remain in its history.
          </p>

          <h2 id="notice">{WITHDRAWN_ON}: three assessments withdrawn</h2>
          <p>
            This is the notice as published on {WITHDRAWN_ON}. The corrected assessments were published
            on {PUBLISHED_ON}, in the <a href="#version-2">version 2 entry</a> above.
          </p>
          <p>
            The assessments of Ryanair, Glencore and BP have been withdrawn. A review of
            the published reports on 3 November 2026 found that their confirmed verdicts
            rested on enforcement records that were wrong or could not be found:
          </p>
          <ul>
            <li>
              <strong>Ryanair:</strong>{' '}the report cited ASA ruling G20-1089921, which
              concerns a 2021 advertisement about Covid-19 vaccination. The ASA&apos;s
              ruling on Ryanair&apos;s emissions advertising is dated 5 February 2020. The
              report also called the EU consumer authorities&apos; action on airline
              climate claims unresolved; Ryanair&apos;s part was resolved with commitments
              in November 2025.
            </li>
            <li>
              <strong>BP:</strong>{' '}the report cited an ASA ruling from July 2019 as a prior
              finding against BP&apos;s advertising. No such ruling could be found. An ASA
              ruling on BP&apos;s fuel advertising from 2 October 2019, G16-1014902, did
              not uphold the complaints.
            </li>
            <li>
              <strong>Glencore:</strong>{' '}the report cited an open investigation by the UK
              Competition and Markets Authority. No such investigation could be found.
            </li>
          </ul>
          <p>
            The review also found that a single company-level rating could place every
            claim from the same company in the confirmed band. The verdicts cannot stand
            as published.
          </p>
          <p>
            The five remaining reports stay online while they are corrected, and each is
            marked as under revision. All eight reports described the Green Claims
            Directive as enforced from September 2026; it was never adopted. Seven stated
            that a claim violates the Empowering Consumers Directive, (EU) 2024/825. The
            reports were published in July, and that directive applies from 27 September
            2026, to marketing aimed at consumers.
          </p>
          <p>
            The pipeline is being changed so that an enforcement record can only be cited
            with a verbatim quotation from the authority&apos;s own page. Corrected
            assessments will be published with a log of what changed.
          </p>
          <p>
            Questions and corrections:{' '}
            <a href="mailto:cm.blomqvist@gmail.com">cm.blomqvist@gmail.com</a>
          </p>
        </div>
      </main>

      <footer>
        <div className="footer-inner">
          <span>© 2026 Prasine Index, Martin Blomqvist</span>
          <div style={{ display: 'flex', gap: 20 }}>
            <a href="https://github.com/MartinBlomqvistDev/prasine-index" target="_blank" rel="noopener">GitHub</a>
            <a href="mailto:cm.blomqvist@gmail.com">Contact</a>
          </div>
        </div>
      </footer>
    </>
  )
}
