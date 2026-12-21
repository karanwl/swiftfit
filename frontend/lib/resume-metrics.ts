






















export const METRICS = {



  /* TIMES, matching `pdf_writer._BASE_FONTS`. Both are PDF base-14 so nothing
     is embedded; the stack falls back through the usual metric clones. */
  fontFamily: 'Times, "Times New Roman", "Liberation Serif", "Nimbus Roman", serif',

  pageWidthIn: 8.5,
  pageHeightIn: 11,
  marginIn: 0.5,
  fontPt: 10,

  leading: 1.2,

  parskipPt: 2,


  listTopsepPt: 1,

  listIndentEm: 1.5,

  headingPt: 12,

  namePt: 17.28,

  headingRulePt: 0.5,

  /* Times x-height, 450/1000. Helvetica's was 0.523. */
  helveticaExRatio: 0.45,


  geometryHeightSlackPt: 2.67,



  typesetCalibration: 1.043,
} as const;

const HEADING_EX_PT = METRICS.helveticaExRatio * METRICS.headingPt;


export const HEADING_SPACE_ABOVE_PT = 0.6 * HEADING_EX_PT;

export const HEADING_RULE_GAP_PT = 0.3 * HEADING_EX_PT;

export const HEADING_SPACE_BELOW_PT = 0.75 * HEADING_EX_PT;


export function usableHeightPt(marginVerticalIn: number): number {
  return METRICS.pageHeightIn * 72 - 2 * marginVerticalIn * 72 + METRICS.geometryHeightSlackPt;
}










export function pageFlowHeightIn(marginVerticalIn: number): number {
  return (usableHeightPt(marginVerticalIn) * METRICS.typesetCalibration) / 72;
}


export function pt(value: number): string {
  return `${Number(value.toFixed(3))}pt`;
}
