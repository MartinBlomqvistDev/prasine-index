// The canonical origin. prasineindex.com redirects here.
export const SITE_URL = 'https://www.prasineindex.com'

// The Open Graph block of a page. A page that sets openGraph replaces the one in the
// root layout, so each page repeats the site name, type and image; the image is the card
// of app/opengraph-image.tsx, and the page's own path is its url.
export function openGraphFor(title: string, description: string, path: string) {
  return {
    title,
    description,
    url: path,
    siteName: 'Prasine Index',
    type: 'website' as const,
    images: [
      {
        url: '/opengraph-image',
        width: 1200,
        height: 630,
        alt: 'Prasine Index: climate claims, checked against public records',
      },
    ],
  }
}

// Assessments currently published on the index.
export const PUBLISHED_SLUGS = [
  'bp-plc',
  'enel-spa',
  'glencore-plc',
  'h-m-group',
  'ikea-group',
  'orsted-a-s',
  'ryanair-holdings-plc',
  'scandinavian-airlines',
  'ssab-ab',
  'volvo-cars',
]

// Version 1 assessments taken down when the index moved to version 2, until the
// company has been assessed again. Empty once every company is reassessed.
export const AWAITING_REASSESSMENT: Record<string, string> = {}

// The date version 2 went live on the site.
export const PUBLISHED_ON = '13 November 2026'

// The date version 3 goes live, and the last day the companies are invited to reply by.
export const VERSION_3_ON = '22 December 2026'
export const VERSION_3_REPLY_BY = '14 January 2027'

// A preview may show the placeholders; a build on the host must not.
if (process.env.VERCEL && `${VERSION_3_ON}${VERSION_3_REPLY_BY}`.includes('[')) {
  throw new Error('Set VERSION_3_ON and VERSION_3_REPLY_BY in lib/site.ts before publishing')
}

// Company scores as published with version 2, for the corrections log.
export const VERSION_2_SCORES: Record<string, number> = {
  'bp-plc': 61,
  'enel-spa': 28,
  'glencore-plc': 61,
  'h-m-group': 18,
  'ikea-group': 46,
  'orsted-a-s': 25,
  'ryanair-holdings-plc': 55,
  'ssab-ab': 46,
}

// What changed for each company between version 2 and version 3, shown on its page.
export const VERSION_3_CHANGES: Record<string, string> = {
  'bp-plc':
    'Company score 61, as before. The 37% cut in emissions scored 43 (28 in version 2): bp\'s report says that 18 MtCO2e of the reduction comes from divestments, which the claim leaves out. One of the five runs gave 19. The statement that sets out the divestments scored 30 (43), and the one on freshwater plans 37 (45).',
  'enel-spa':
    'Company score 28, as before. No counted claim changed band. The claim left out of the score, which dates zero emissions to 2024, scored 54 (62).',
  'glencore-plc':
    'Company score 61, as before. The statement that a 2030 target was announced in 2024 scored 19 (45), because Glencore\'s transition plan confirms it. The score covers the announcement and says nothing about whether the target is sufficient. The claim that decides the finding gave 19, 44, 63, 64 and 65 in its five runs.',
  'h-m-group':
    'Company score 41 (18). H&M says its 41% cut in Scope 1 and 2 emissions since 2019 was mainly linked to increased purchasing of renewable electricity. Its 2025 report confirms the cut. The energy table in the same report shows 38% less renewable energy purchased in 2025 than in 2019, a renewable share of electricity of 95% against 96%, and 37% lower electricity use. Version 2 did not have the 2019 figures from that table. The claim scored 45 (15).',
  'ikea-group':
    'Company score 41 (46). The statement on moving to new targets scored 25 (44). The Science Based Targets initiative\'s register confirms the earlier targets, and no record contradicts the claim.',
  'orsted-a-s':
    'Company score 41 (25). Ørsted says its nature-based projects will generate carbon credits corresponding to its remaining Scope 1 and 2 emissions. A text search of all 218 pages of its annual report found no figure for the volume of credits. The claim scored 48 (36). The claim on its net-zero target scored 14 (24).',
  'ryanair-holdings-plc':
    'Company score 61 (55). The claim on a pathway to net zero scored 63 (58), which moves it to “Conflicts with records”. For a company-wide climate pledge, lobbying that LobbyMap rates D or lower counts as evidence against the claim, and Ryanair is rated D. Version 2 also read TPI\'s assessment, which counted in the company\'s favour. With that record included, five runs on 11 December 2026 gave 56, 62, 63, 63 and 63. Two pages the claims came from have changed since they were first read. One is no longer online, and the other no longer has the words “and bring us closer to our goal of net-zero carbon emissions by 2050”.',
  'ssab-ab':
    'Company score 45 (46). The claim about the forest machine maker Ponsse\'s aim of zero carbon emissions scored 43 (35). The page gives no target year, baseline or plan.',
}

// Claims that were assessed and are left out of a company's score, by slug. Each must be
// stated in a note under the report's claims table; the build fails when the notes and
// this list disagree.
export const UNCOUNTED_CLAIMS: Record<string, number> = {
  'enel-spa': 1,
}

export const WITHDRAWN_ON = '5 November 2026'

// The version 1 assessments withdrawn on WITHDRAWN_ON, with the reasons given in
// the corrections log. All three companies were assessed again with version 2.
export const WITHDRAWN_REASONS: Record<string, { company: string; reason: string }> = {
  'ryanair-holdings-plc': {
    company: 'Ryanair Holdings plc',
    reason:
      "The report cited ASA ruling G20-1089921, which concerns a 2021 advertisement about Covid-19 vaccination. The ASA's ruling on Ryanair's emissions advertising is dated 5 February 2020. The report also called the EU consumer authorities' action on airline climate claims unresolved; Ryanair's part was resolved with commitments in November 2025.",
  },
  'glencore-plc': {
    company: 'Glencore plc',
    reason:
      'The report cited an open investigation by the UK Competition and Markets Authority. No such investigation could be found.',
  },
  'bp-plc': {
    company: 'BP plc',
    reason:
      "The report cited an ASA ruling from July 2019 as a prior finding against BP's advertising. No such ruling could be found.",
  },
}

// Assessments currently withdrawn. A withdrawn URL shows the withdrawal instead
// of a 404, so anyone holding an old link reads why.
export const WITHDRAWN: Record<string, { company: string; reason: string }> = Object.fromEntries(
  Object.entries(AWAITING_REASSESSMENT).map(([slug, company]) => [
    slug,
    {
      company,
      reason: `The version 1 assessment of ${company} was taken down on ${PUBLISHED_ON}, when the index moved to version 2 of the method. ${company} will be assessed again with version 2.`,
    },
  ]),
)

// Company scores of the version 1 assessments that stayed online until version 2, for
// the corrections log. The three withdrawn ones are shown as withdrawn, without a score.
export const VERSION_1_SCORES: Record<string, number> = {
  'enel-spa': 55,
  'ikea-group': 50,
  'ssab-ab': 45,
  'h-m-group': 41,
  'orsted-a-s': 18,
}

// Summaries in Swedish for the Swedish companies, shown under the company name. Each is
// written for one company score; the build fails when the report's score differs, so a
// new assessment cannot keep a summary of the old one.
export const SWEDISH_SUMMARIES: Record<string, { score: number; text: string }> = {
  'h-m-group': {
    score: 41,
    text:
      'H&M får 41 av 100 (”Not fully supported”) på en skala från 0, där registren stöder påståendet, till 100, där ett officiellt register visar att det är falskt. ' +
      'Högst poäng av de sju påståendena, 45, fick uppgiften att utsläppen i scope 1 och 2 har minskat med 41 procent sedan 2019, främst genom ökade inköp av förnybar el. ' +
      'Minskningen stämmer med H&M:s års- och hållbarhetsredovisning för 2025. ' +
      'Energitabellen i samma redovisning visar att inköpen av förnybar energi var 38 procent lägre 2025 än 2019. ' +
      'Andelen förnybar el var 95 procent mot 96 procent 2019, och elförbrukningen minskade med 37 procent. ' +
      'De andra sex påståendena fick mellan 7 och 20 poäng (”Supported by records”).',
  },
  'ssab-ab': {
    score: 45,
    text:
      'SSAB får 45 av 100 (”Not fully supported”) på en skala från 0, där registren stöder påståendet, till 100, där ett officiellt register visar att det är falskt. ' +
      'Högst poäng av de sju påståendena, 48, fick en text på SSAB:s webbsida om att hela ståltillverkningen blir ”virtually emission-free” när vätgasen görs med fossilfri el. ' +
      'SSAB:s egen vägledning stöder själva mekanismen, att vatten är den enda biprodukten när järnmalmen reduceras med vätgas. ' +
      'Varken vägledningen eller webbsidan anger hur stora utsläpp som blir kvar i hela processen, så formuleringen går inte att kontrollera som den står.',
  },
  'scandinavian-airlines': {
    score: 49,
    text:
      'SAS får 49 av 100 (”Not fully supported”) på en skala från 0, där registren stöder påståendet, till 100, där ett officiellt register visar att det är falskt. ' +
      'Högst poäng av de sju påståendena, 52, fick målet om nettonollutsläpp före 2050. ' +
      'Sidan där målet står anger varken basår, vilka utsläpp som räknas eller hur målet ska nås. ' +
      'Målet om 25 procent lägre utsläpp 2025 än 2005 fick 27. ' +
      'Enligt SAS årsredovisning var utsläppen 29 procent lägre redan räkenskapsåret 2024, men någon siffra för 2025 har inte hittats. ' +
      'I november 2025 åtog sig SAS och 20 andra flygbolag att ändra sin miljömarknadsföring efter en dialog med EU-kommissionen och konsumentmyndigheterna. ' +
      'Kommissionens pressmeddelande nämner inga böter och inget beslut om regelbrott mot SAS.',
  },
  'volvo-cars': {
    score: 41,
    text:
      'Volvo Cars får 41 av 100 (”Not fully supported”) på en skala från 0, där registren stöder påståendet, till 100, där ett officiellt register visar att det är falskt. ' +
      'Högst poäng av de fem påståendena, 45, fick uppgiften att målet om nettonollutsläpp 2040 är förenligt med 1,5-gradersmålet. ' +
      'Registret hos Science Based Targets initiative visar godkända mål för 2030 och inget godkänt nettonollmål. ' +
      'Två påståenden fick ”Supported by records”: att målen för 2030 är godkända (5 poäng) och att 87 procent av energin i den egna verksamheten var klimatneutral 2025 (18 poäng). ' +
      'Den andra uppgiften bygger på bolagets egen redovisning, som är granskad med begränsad säkerhet.',
  },
}
