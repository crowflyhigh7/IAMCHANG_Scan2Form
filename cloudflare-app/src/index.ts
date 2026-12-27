export interface Env {
  ASSETS: Fetcher;
  GEMINI_API_KEY?: string;
  GEMINI_MODEL?: string;
}

interface LockedCellInput {
  key: string;
  row: number;
  col: number;
  rowspan: number;
  colspan: number;
  bbox_pct: [number, number, number, number];
  bg_color_hex: string | null;
  borders: {
    top: string;
    bottom: string;
    left: string;
    right: string;
  };
}

interface LockedTableInput {
  id: string;
  table_width_mm?: number;
  space_before_mm?: number;
  y_start_pct?: number;
  y_end_pct?: number;
  col_widths_pct: number[];
  row_heights_mm: number[];
  cells: LockedCellInput[];
}

interface MarginsInput {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

interface AnalyzeRequestBody {
  imageBase64?: string;
  mimeType?: string;
  pageIndex?: number;
  mode?: "ai_only" | "fill_grid";
  orientation?: "portrait" | "landscape";
  excludeSecurityMeta?: boolean;
  margins_mm?: MarginsInput;
  lockedTables?: LockedTableInput[];
}

const SYSTEM_PROMPT = `당신은 스캔된 한국어/영문 문서 이미지를 실무에서 바로 편집 가능한 Word(.docx) 및 Excel(.xlsx) 서식으로 복원하는 정밀 문서 구조 분석 엔진입니다.
반드시 아래 JSON 스키마만 출력하고 마크다운 코드펜스나 설명을 추가하지 마세요.

출력 JSON 스키마:
{
  "orientation": "portrait" | "landscape",
  "margins_mm": { "top": 12, "right": 12, "bottom": 12, "left": 12 },
  "elements": [
    {
      "kind": "paragraph",
      "id": "p1",
      "text": "문단 텍스트",
      "font_size_pt": 11,
      "bold": false,
      "underline": false,
      "h_align": "left" | "center" | "right",
      "color_hex": "000000",
      "border_bottom_hex": null | "CCCCCC",
      "space_before_pt": 0,
      "space_after_pt": 4
    },
    {
      "kind": "table",
      "id": "t1",
      "col_widths_pct": [10, 20, ...],
      "row_heights_mm": [10, 12, ...],
      "cells": [
        {
          "row": 0,
          "col": 0,
          "rowspan": 1,
          "colspan": 1,
          "bg_color_hex": null | "E4E8EE",
          "v_align": "top" | "center" | "bottom",
          "borders": {
            "top": "thin" | "medium" | "thick" | "double" | "dashed" | "none",
            "bottom": "thin" | "medium" | "thick" | "double" | "dashed" | "none",
            "left": "thin" | "medium" | "thick" | "double" | "dashed" | "none",
            "right": "thin" | "medium" | "thick" | "double" | "dashed" | "none"
          },
          "lines": [
            {
              "text": "줄 텍스트",
              "font_size_pt": 10.5,
              "bold": false,
              "underline": false,
              "h_align": "left" | "center" | "right",
              "color_hex": "000000",
              "space_before_pt": 0
            }
          ]
        }
      ]
    }
  ]
}

중요 규칙:
1. col_widths_pct 배열의 길이는 표의 전체 세로 열(column) 수와 정확히 같아야 하며 합은 100이어야 합니다. 표의 실제 가로 비율을 충실히 반영하되, 상하 다른 열 분할(결재란, 다중 항목 행 등)을 모두 수용할 수 있는 공통 열 그리드를 설계하세요.
2. 각 행(row)마다 셀들의 colspan 합이 col_widths_pct 길이와 일치하는지 반드시 검산하세요. 우측 결재란이나 우측 입력란이 누락되거나 잘리면 안 됩니다. 결재 칸의 rowspan은 결재란 높이에만 맞추고 아래 데이터 행을 침범하지 마세요.
3. row_heights_mm는 각 행의 실제 세로 높이(mm)를 반영하세요(예: 넓은 내용 입력 칸은 50~90mm, 하단 서명/제출 칸은 30~55mm).
4. 모든 셀은 row, col, rowspan, colspan이 겹치지 않고 전체 그리드를 빈틈없이 채워야 합니다. 빈 셀도 lines: [] 로 포함하세요.
5. 줄별(lines) 스타일을 매우 정확하게 분리하세요:
   - 큰 문서 제목은 font_size_pt: 20~26, bold: true, underline: true(밑줄이 있는 경우).
   - 한 셀 안에 여러 줄이 있고 크기가 다르면(예: 본문 10.5pt + 하단 수신처/기관명 14~16pt bold), 각 줄을 별도 line 객체로 넣고 줄 사이 넓은 간격은 space_before_pt(예: 12~24)로 표현하세요.
   - 양식 내 기입용 빈칸("20    년    월    일" 등)의 공백을 그대로 유지하세요.
   - 직인 표시 "(인)", 체크박스 "☐"/"☑"도 빠뜨리지 마세요.
6. 배경색이 흰색이면 bg_color_hex는 null로, 회색/연한 색 음영이 있으면 6자리 HEX(예: "EAECEF")로 지정하세요.`;

const FILL_GRID_SYSTEM_PROMPT = `당신은 스캔된 문서 이미지에서 픽셀 검출로 이미 확정된 표 격자(lockedTables)의 각 셀에 텍스트와 줄별 스타일만 정확히 채워 넣는 엔진입니다.
표의 행/열/병합(row, col, rowspan, colspan, col_widths_pct, row_heights_mm)은 절대 변경하지 마세요.
반드시 아래 JSON 스키마만 출력하고 마크다운 코드펜스나 설명을 추가하지 마세요.

출력 JSON 스키마:
{
  "orientation": "portrait" | "landscape",
  "outside_paragraphs": [
    {
      "before_table_id": "t_1" | "t_2" | null,
      "y_pct": 8.5,
      "position": "above" | "below",
      "text": "표 바깥에 있는 제목/인적사항/소제목/본문",
      "font_size_pt": 11,
      "bold": false,
      "underline": false,
      "h_align": "left" | "center" | "right",
      "color_hex": "000000",
      "border_bottom_hex": null | "CCCCCC"
    }
  ],
  "image_boxes": [
    {
      "before_table_id": "t_1" | null,
      "kind": "photo" | "logo" | "stamp",
      "bbox_pct": [10, 12, 26, 30],
      "h_align": "left" | "center" | "right"
    }
  ],
  "cell_fills": {
    "<cell_key>": {
      "v_align": "top" | "center" | "bottom",
      "lines": [
        {
          "text": "줄 텍스트",
          "font_size_pt": 10.5,
          "bold": false,
          "underline": false,
          "h_align": "left" | "center" | "right",
          "color_hex": "000000",
          "space_before_pt": 0
        }
      ]
    }
  }
}

중요 규칙:
1. 제공된 lockedTables의 모든 셀 key를 하나도 빠뜨리지 말고 확인하세요. 각 셀의 bbox_pct([x1%, y1%, x2%, y2%]) 위치를 이미지에서 직접 보고 그 칸 안에 있는 글자만 추출하세요.
2. 특히 작은 1~3글자 한글 라벨(항목명, 결재 직책 등)도 절대 누락하지 마세요. 실제로 비어 있는 입력칸은 lines: [] 로 두세요.
3. 큰 문서 제목은 font_size_pt: 20~26, bold: true, underline: true(밑줄이 있는 경우)로 지정하세요.
4. 한 셀 안에 여러 줄이 있고 크기가 다르면(예: 본문 10.5pt + 하단 수신처/기관명 14~16pt bold), 각 줄을 별도 line 객체로 분리하고 줄 사이 넓은 여백은 space_before_pt(12~24)로 지정하세요.
5. 양식 내 기입용 빈칸("20    년    월    일" 등)의 공백과 직인 표시 "(인)", 체크박스 "☐"/"☑"도 정확히 유지하세요.
6. **표 바깥 영역(페이지 맨 위 y=0%부터 맨 아래 y=100%까지)을 절대 건너뛰지 마세요!** 첫 번째 표("t_1") 위쪽에 있는 큰 문서 제목, 성명/연락처/이메일/주소/요약 줄, 그리고 표 사이의 소제목(예: 학력, 자격증, 경력 등)을 **빠짐없이 한 줄씩 또는 문단별로** outside_paragraphs에 넣고, 페이지 세로 위치(y_pct, 0~100)와 바로 아래 표의 id(before_table_id)를 정확히 지정하세요.
7. 표 바깥에 증명사진·로고·도장 등 시각 이미지가 있으면 image_boxes에 정확한 bbox_pct([x1%, y1%, x2%, y2%])와 before_table_id를 함께 출력하세요.
8. 각 셀의 세로 좌표(bbox_pct[1]~bbox_pct[3])를 이미지와 대조해 위·아래 행으로 한 칸씩 밀리지 않게 정확히 매칭하세요.
9. 다단 헤더(예: 상위 분류 행 + 하위 세부 열 행 + 빈 데이터 행)는 반드시 각 셀의 bbox_pct([x1%, y1%, x2%, y2%])를 기준으로 정확히 채워 하위 헤더가 아래 빈 데이터 행이나 옆 좁은 열로 밀리지 않게 하세요. 또한 증명사진이 표 셀 내부에 있더라도 정확한 bbox_pct로 image_boxes에 함께 출력하세요.`;

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function logEvent(level: "info" | "error", event: string, detail: Record<string, unknown> = {}): void {
  console.log(JSON.stringify({ ts: new Date().toISOString(), level, event, ...detail }));
}

function stripMarkdownFences(raw: string): string {
  const trimmed = raw.trim();
  if (trimmed.startsWith("```")) {
    return trimmed.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "").trim();
  }
  return trimmed;
}

interface RawCell {
  row: number;
  col: number;
  rowspan?: number;
  colspan?: number;
  [key: string]: unknown;
}

interface RawElement {
  kind?: string;
  col_widths_pct?: number[];
  row_heights_mm?: number[];
  cells?: RawCell[];
  [key: string]: unknown;
}

interface OutsideParaInput {
  before_table_id?: string | null;
  y_pct?: number;
  position?: "above" | "below";
  text?: string;
  font_size_pt?: number;
  bold?: boolean;
  underline?: boolean;
  h_align?: "left" | "center" | "right";
  color_hex?: string;
  border_bottom_hex?: string | null;
}

interface ImageBoxInput {
  before_table_id?: string | null;
  kind?: "photo" | "logo" | "stamp";
  bbox_pct?: [number, number, number, number];
  h_align?: "left" | "center" | "right";
}

interface FillGridResult {
  orientation?: "portrait" | "landscape";
  outside_paragraphs?: OutsideParaInput[];
  image_boxes?: ImageBoxInput[];
  cell_fills?: Record<
    string,
    {
      v_align?: "top" | "center" | "bottom";
      lines?: Array<{
        text?: string;
        font_size_pt?: number;
        bold?: boolean;
        underline?: boolean;
        h_align?: "left" | "center" | "right";
        color_hex?: string;
        space_before_pt?: number;
      }>;
    }
  >;
}

function assembleLockedGridPage(
  lockedTables: LockedTableInput[],
  fill: FillGridResult,
  marginsMm?: MarginsInput,
  lockedOrientation?: "portrait" | "landscape",
) {
  const elements: unknown[] = [];
  const outside = Array.isArray(fill.outside_paragraphs) ? fill.outside_paragraphs : [];
  const imageBoxes = Array.isArray(fill.image_boxes) ? fill.image_boxes : [];
  const fills = fill.cell_fills || {};
  const firstTableId = lockedTables[0]?.id;
  const resolvedOrientation = lockedOrientation || (fill.orientation === "landscape" ? "landscape" : "portrait");
  const pageWmm = resolvedOrientation === "landscape" ? 297 : 210;
  let hasTopContent = false;
  let pCounter = 0;
  let imgCounter = 0;
  let splitCounter = 0;

  const toParaObj = (p: OutsideParaInput) => {
    pCounter += 1;
    return {
      kind: "paragraph",
      id: `p_out_${pCounter}`,
      text: p.text || "",
      font_size_pt: p.font_size_pt || 11,
      bold: Boolean(p.bold),
      underline: Boolean(p.underline),
      h_align: p.h_align || "left",
      color_hex: p.color_hex || "000000",
      border_bottom_hex: p.border_bottom_hex || null,
      space_before_pt: 2,
      space_after_pt: 2,
    };
  };

  const toImgObj = (im: ImageBoxInput) => {
    imgCounter += 1;
    const bbox = im.bbox_pct!;
    const wPct = Math.max(4, Math.min(80, Number(bbox[2]) - Number(bbox[0])));
    return {
      kind: "image",
      id: `img_out_${imgCounter}`,
      image_kind: im.kind || "photo",
      bbox_pct: bbox,
      width_mm: Number(((wPct / 100) * pageWmm).toFixed(1)),
      h_align: im.h_align || "left",
    };
  };

  const emitSlot = (slotParas: OutsideParaInput[], slotImages: ImageBoxInput[]) => {
    const usedParas = new Set<number>();
    const items: Array<{ y_sort: number; node: unknown }> = [];

    slotImages.forEach((im) => {
      if (!Array.isArray(im.bbox_pct) || im.bbox_pct.length !== 4) return;
      const imgY1 = Number(im.bbox_pct[1]);
      const imgY2 = Number(im.bbox_pct[3]);
      const imgCenterX = (Number(im.bbox_pct[0]) + Number(im.bbox_pct[2])) * 0.5;
      const matched: OutsideParaInput[] = [];

      slotParas.forEach((p, idx) => {
        if (usedParas.has(idx) || typeof p.y_pct !== "number") return;
        if (p.y_pct >= imgY1 - 3 && p.y_pct <= imgY2 + 3) {
          usedParas.add(idx);
          matched.push(p);
        }
      });

      if (matched.length > 0) {
        matched.sort((a, b) => (a.y_pct ?? 0) - (b.y_pct ?? 0));
        splitCounter += 1;
        items.push({
          y_sort: Math.min(imgY1, ...matched.map((m) => m.y_pct ?? imgY1)),
          node: {
            kind: "split_row",
            id: `split_${splitCounter}`,
            image_side: imgCenterX < 50 ? "left" : "right",
            image: toImgObj(im),
            paragraphs: matched.map(toParaObj),
          },
        });
      } else {
        items.push({ y_sort: imgY1, node: toImgObj(im) });
      }
    });

    slotParas.forEach((p, idx) => {
      if (!usedParas.has(idx)) {
        items.push({ y_sort: typeof p.y_pct === "number" ? p.y_pct : 50, node: toParaObj(p) });
      }
    });

    items.sort((a, b) => a.y_sort - b.y_sort);
    items.forEach((it) => elements.push(it.node));
    return items.length > 0;
  };

  const usedParaIdx = new Set<number>();
  const usedImgIdx = new Set<number>();
  type CollapseBox = {
    minR: number;
    maxR: number;
    minC: number;
    maxC: number;
    image: { bbox_pct: [number, number, number, number]; width_mm: number };
  };
  const tableCollapses = new Map<string, CollapseBox[]>();

  imageBoxes.forEach((im, iIdx) => {
    if (!Array.isArray(im.bbox_pct) || im.bbox_pct.length !== 4) return;
    const [ix1, iy1, ix2, iy2] = im.bbox_pct.map(Number);
    const cx = (ix1 + ix2) * 0.5;
    const cy = (iy1 + iy2) * 0.5;

    for (const tbl of lockedTables) {
      const matchingCells = tbl.cells.filter((c) => {
        if (!Array.isArray(c.bbox_pct) || c.bbox_pct.length !== 4) return false;
        const [bx1, by1, bx2, by2] = c.bbox_pct.map(Number);
        const cellArea = Math.max(0.01, (bx2 - bx1) * (by2 - by1));
        const interW = Math.max(0, Math.min(ix2, bx2) - Math.max(ix1, bx1));
        const interH = Math.max(0, Math.min(iy2, by2) - Math.max(iy1, by1));
        const overlaps20 = interW * interH >= 0.2 * cellArea;
        const containsCenter = cx >= bx1 - 1.5 && cx <= bx2 + 1.5 && cy >= by1 - 1.5 && cy <= by2 + 1.5;
        return overlaps20 || containsCenter;
      });
      if (!matchingCells.length) continue;

      const minR = Math.min(...matchingCells.map((c) => c.row));
      const maxR = Math.max(...matchingCells.map((c) => c.row + (c.rowspan || 1) - 1));
      const minC = Math.min(...matchingCells.map((c) => c.col));
      const maxC = Math.max(...matchingCells.map((c) => c.col + (c.colspan || 1) - 1));

      const existingCollapses = tableCollapses.get(tbl.id) || [];
      const intersectsCollapse = existingCollapses.some(
        (cb) => !(maxR < cb.minR || minR > cb.maxR || maxC < cb.minC || minC > cb.maxC),
      );
      if (intersectsCollapse) continue;

      const regionCells = tbl.cells.filter((c) => {
        const cr2 = c.row + (c.rowspan || 1) - 1;
        const cc2 = c.col + (c.colspan || 1) - 1;
        return !(cr2 < minR || c.row > maxR || cc2 < minC || c.col > maxC);
      });
      const allEmpty = regionCells.every((c) => {
        const lines = fills[c.key]?.lines || [];
        return lines.every((ln) => !ln.text || !ln.text.trim());
      });
      if (!allEmpty) continue;

      existingCollapses.push({
        minR,
        maxR,
        minC,
        maxC,
        image: {
          bbox_pct: im.bbox_pct,
          width_mm: Math.max(10, Math.round(((ix2 - ix1) / 100) * pageWmm)),
        },
      });
      tableCollapses.set(tbl.id, existingCollapses);
      usedImgIdx.add(iIdx);
      break;
    }
  });

  lockedTables.forEach((tbl, tIdx) => {
    const collapses = tableCollapses.get(tbl.id) || [];
    if (tIdx === 0) {
      const topWideEmpty = tbl.cells.find((c) => {
        if (c.row !== 0 || !Array.isArray(c.bbox_pct) || c.bbox_pct.length !== 4) return false;
        if (Number(c.bbox_pct[2]) - Number(c.bbox_pct[0]) < 40) return false;
        const cr2 = c.row + (c.rowspan || 1) - 1;
        const cc2 = c.col + (c.colspan || 1) - 1;
        const inCollapse = collapses.some(
          (cb) => !(cr2 < cb.minR || c.row > cb.maxR || cc2 < cb.minC || c.col > cb.maxC),
        );
        if (inCollapse) return false;
        const existingLines = fills[c.key]?.lines || [];
        return existingLines.every((ln) => !ln.text || !ln.text.trim());
      });
      if (topWideEmpty && Array.isArray(topWideEmpty.bbox_pct)) {
        const [ , cy1, , cy2 ] = topWideEmpty.bbox_pct.map(Number);
        const insideParas: OutsideParaInput[] = [];
        outside.forEach((p, oIdx) => {
          if (usedParaIdx.has(oIdx) || !p.text || typeof p.y_pct !== "number") return;
          if (p.y_pct >= cy1 - 1.5 && p.y_pct <= cy2 + 1.5) {
            usedParaIdx.add(oIdx);
            insideParas.push(p);
          }
        });
        if (insideParas.length) {
          insideParas.sort((a, b) => (a.y_pct ?? 0) - (b.y_pct ?? 0));
          fills[topWideEmpty.key] = {
            v_align: "center",
            lines: insideParas.map((p, idx) => ({
              text: p.text || "",
              font_size_pt: p.font_size_pt || 11,
              bold: Boolean(p.bold),
              underline: Boolean(p.underline),
              h_align: p.h_align || "center",
              color_hex: p.color_hex || "000000",
              space_before_pt: idx > 0 ? 4 : 0,
            })),
          };
        }
      }
    }

    const slotImages: ImageBoxInput[] = [];
    const slotParas: OutsideParaInput[] = [];

    imageBoxes.forEach((im, iIdx) => {
      if (usedImgIdx.has(iIdx)) return;
      const isBeforeThisTable =
        im.before_table_id === tbl.id ||
        (im.before_table_id === undefined &&
          tIdx === 0 &&
          Array.isArray(im.bbox_pct) &&
          typeof tbl.y_start_pct === "number" &&
          im.bbox_pct[3] <= tbl.y_start_pct + 5);
      if (isBeforeThisTable) {
        usedImgIdx.add(iIdx);
        slotImages.push(im);
      }
    });
    outside.forEach((p, oIdx) => {
      if (usedParaIdx.has(oIdx) || !p.text) return;
      const matchesTarget = p.before_table_id === tbl.id;
      const legacyAboveFirst = !p.before_table_id && tIdx === 0 && p.position === "above";
      if (matchesTarget || legacyAboveFirst) {
        usedParaIdx.add(oIdx);
        slotParas.push(p);
      }
    });

    const insertedAboveThis = emitSlot(slotParas, slotImages);
    if (insertedAboveThis && tbl.id === firstTableId) hasTopContent = true;

    const finalCells: unknown[] = [];
    tbl.cells.forEach((c) => {
      const cr2 = c.row + (c.rowspan || 1) - 1;
      const cc2 = c.col + (c.colspan || 1) - 1;
      const inCollapse = collapses.some(
        (cb) => !(cr2 < cb.minR || c.row > cb.maxR || cc2 < cb.minC || c.col > cb.maxC),
      );
      if (inCollapse) return;
      const cf = fills[c.key] || {};
      finalCells.push({
        row: c.row,
        col: c.col,
        rowspan: c.rowspan,
        colspan: c.colspan,
        bg_color_hex: c.bg_color_hex,
        v_align: cf.v_align || "center",
        borders: c.borders,
        lines: Array.isArray(cf.lines) ? cf.lines : [],
      });
    });
    collapses.forEach((cb) => {
      finalCells.push({
        row: cb.minR,
        col: cb.minC,
        rowspan: cb.maxR - cb.minR + 1,
        colspan: cb.maxC - cb.minC + 1,
        bg_color_hex: null,
        v_align: "center",
        borders: { top: "thin", bottom: "thin", left: "thin", right: "thin" },
        lines: [],
        image: cb.image,
      });
    });

    elements.push({
      kind: "table",
      id: tbl.id,
      table_width_mm: tbl.table_width_mm,
      space_before_mm: insertedAboveThis ? 2 : (tbl.space_before_mm || 0),
      col_widths_pct: tbl.col_widths_pct,
      row_heights_mm: tbl.row_heights_mm,
      cells: finalCells,
    });
  });

  const tailImages = imageBoxes.filter((_, iIdx) => !usedImgIdx.has(iIdx));
  const tailParas = outside.filter((p, oIdx) => !usedParaIdx.has(oIdx) && Boolean(p.text));
  emitSlot(tailParas, tailImages);

  const finalMargins = marginsMm ? { ...marginsMm } : { top: 12, right: 12, bottom: 12, left: 12 };
  if (hasTopContent) {
    finalMargins.top = 12;
  }

  return {
    orientation: resolvedOrientation,
    margins_mm: finalMargins,
    elements,
  };
}

function normalizePageIR(page: { elements?: RawElement[]; [key: string]: unknown }): unknown {
  if (!page || !Array.isArray(page.elements)) return page;

  for (const elem of page.elements) {
    if (elem.kind !== "table" || !Array.isArray(elem.cells)) continue;

    for (const cell of elem.cells) {
      cell.row = Math.max(0, Math.round(Number(cell.row) || 0));
      cell.col = Math.max(0, Math.round(Number(cell.col) || 0));
      cell.rowspan = Math.max(1, Math.round(Number(cell.rowspan) || 1));
      cell.colspan = Math.max(1, Math.round(Number(cell.colspan) || 1));
    }

    // Sort top-to-bottom, left-to-right and trim any rowspan that collides with a cell below it
    elem.cells.sort((a, b) => a.row - b.row || a.col - b.col);
    for (let i = 0; i < elem.cells.length; i++) {
      const top = elem.cells[i];
      const tC1 = top.col;
      const tC2 = top.col + (top.colspan ?? 1);
      for (let j = i + 1; j < elem.cells.length; j++) {
        const other = elem.cells[j];
        if (other.row > top.row && other.row < top.row + (top.rowspan ?? 1)) {
          const oC1 = other.col;
          const oC2 = other.col + (other.colspan ?? 1);
          if (Math.max(tC1, oC1) < Math.min(tC2, oC2)) {
            top.rowspan = Math.max(1, other.row - top.row);
          }
        }
      }
    }

    const maxRow = Math.max(
      Array.isArray(elem.row_heights_mm) ? elem.row_heights_mm.length : 0,
      ...elem.cells.map((c) => c.row + (c.rowspan ?? 1)),
    );
    const maxCol = Math.max(
      Array.isArray(elem.col_widths_pct) ? elem.col_widths_pct.length : 0,
      ...elem.cells.map((c) => c.col + (c.colspan ?? 1)),
    );

    const rowHeights = Array.isArray(elem.row_heights_mm) ? [...elem.row_heights_mm] : [];
    while (rowHeights.length < maxRow) rowHeights.push(10);
    elem.row_heights_mm = rowHeights;

    const colWidths = Array.isArray(elem.col_widths_pct) ? [...elem.col_widths_pct] : [];
    const avgCol = colWidths.length > 0 ? Math.max(4, 100 / Math.max(1, maxCol)) : 100 / Math.max(1, maxCol);
    while (colWidths.length < maxCol) colWidths.push(avgCol);
    const totalW = colWidths.reduce((acc, v) => acc + (Number(v) || 0), 0) || 100;
    elem.col_widths_pct = colWidths.map((v) => Number((((Number(v) || 0) / totalW) * 100).toFixed(2)));
  }
  return page;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);

    if (url.pathname === "/api/health" && request.method === "GET") {
      return jsonResponse({
        status: "ok",
        mode: "cloudflare-gemini",
        model: env.GEMINI_MODEL || "gemini-2.5-flash",
        has_server_key: Boolean(env.GEMINI_API_KEY),
      });
    }

    if (url.pathname === "/api/analyze" && request.method === "POST") {
      const apiKey = env.GEMINI_API_KEY || request.headers.get("X-Gemini-Api-Key") || "";
      if (!apiKey.trim()) {
        return jsonResponse(
          {
            error:
              "GEMINI_API_KEY가 설정되지 않았습니다. 우측 상단 [API 키 설정]에 키를 입력하거나 서버에 wrangler secret put GEMINI_API_KEY로 등록해 주세요.",
          },
          400,
        );
      }

      let body: AnalyzeRequestBody;
      try {
        body = (await request.json()) as AnalyzeRequestBody;
      } catch {
        return jsonResponse({ error: "잘못된 JSON 요청입니다." }, 400);
      }

      const imageBase64 = body.imageBase64?.trim();
      const mimeType = body.mimeType || "image/png";
      if (!imageBase64) {
        return jsonResponse({ error: "imageBase64가 필요합니다." }, 400);
      }

      const primaryModel = env.GEMINI_MODEL || "gemini-2.5-flash";
      const candidateModels = Array.from(
        new Set([primaryModel, "gemini-2.5-flash-lite", "gemini-2.0-flash"]),
      );

      const isFillGrid = body.mode === "fill_grid" && Array.isArray(body.lockedTables) && body.lockedTables.length > 0;
      const manifest = isFillGrid
        ? body.lockedTables!.map((t) => ({
            id: t.id,
            y_start_pct: t.y_start_pct,
            y_end_pct: t.y_end_pct,
            cells: t.cells.map((c) => ({
              key: c.key,
              row: c.row,
              col: c.col,
              rowspan: c.rowspan,
              colspan: c.colspan,
              bbox_pct: c.bbox_pct,
            })),
          }))
        : null;

      const excludeMeta = body.excludeSecurityMeta !== false;
      const metaExclusionNote = excludeMeta
        ? "\n[제외 규칙] 문서확인번호, 시점확인/진본 스탬프, 쪽수(1/1), QR코드, 2D 진위확인 바코드, 전자발급 진위확인 안내 문구(예: '◆ 본 증명서는 인터넷으로 발급되었으며...')는 출력하지 말고 제외하세요."
        : "";

      const userPrompt = isFillGrid
        ? `확정된 표 격자(lockedTables)의 각 셀 key와 좌표(bbox_pct)는 다음과 같습니다. 모든 key를 빠짐없이 확인해 cell_fills와 표 바깥 문구(outside_paragraphs)만 JSON으로 출력하세요. 문단 아래에 가로 구분선이 있으면 border_bottom_hex에 6자리 HEX를 넣으세요.${metaExclusionNote}\n${JSON.stringify(manifest)}`
        : `이 스캔 문서 페이지(pageIndex=${body.pageIndex ?? 0})의 레이아웃, 병합 셀, 줄별 폰트 크기/굵기/밑줄/정렬/여백, 테두리, 문단 하단 구분선(border_bottom_hex)을 정밀하게 JSON으로 추출하세요.${metaExclusionNote}`;

      const started = Date.now();
      try {
        let geminiJson: {
          candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
        } | null = null;
        let usedModel = primaryModel;
        let lastStatus = 502;
        let lastErrText = "";

        for (const candidate of candidateModels) {
          const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(
            candidate,
          )}:generateContent?key=${encodeURIComponent(apiKey.trim())}`;

          const generationConfig: Record<string, unknown> = {
            temperature: 0.1,
            maxOutputTokens: 16384,
            responseMimeType: "application/json",
          };
          if (candidate.startsWith("gemini-2.5")) {
            generationConfig.thinkingConfig = {
              thinkingBudget: isFillGrid ? 1024 : 2048,
            };
          }

          const maxAttempts = candidate === primaryModel ? 2 : 1;
          for (let attempt = 1; attempt <= maxAttempts; attempt++) {
            const geminiRes = await fetch(endpoint, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                systemInstruction: {
                  parts: [{ text: isFillGrid ? FILL_GRID_SYSTEM_PROMPT : SYSTEM_PROMPT }],
                },
                contents: [
                  {
                    role: "user",
                    parts: [
                      { text: userPrompt },
                      {
                        inlineData: {
                          mimeType,
                          data: imageBase64,
                        },
                      },
                    ],
                  },
                ],
                generationConfig,
              }),
            });

            if (geminiRes.ok) {
              geminiJson = (await geminiRes.json()) as {
                candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
              };
              usedModel = candidate;
              break;
            }

            lastStatus = geminiRes.status;
            lastErrText = await geminiRes.text();
            logEvent("error", "gemini_api_error", {
              model: candidate,
              attempt,
              status: lastStatus,
              errText: lastErrText.slice(0, 250),
            });

            const retryable = lastStatus === 429 || lastStatus === 500 || lastStatus === 503;
            if (!retryable) {
              return jsonResponse(
                { error: `Gemini API 오류 (${lastStatus}): ${lastErrText.slice(0, 200)}` },
                502,
              );
            }
            if (attempt < maxAttempts) {
              await new Promise((r) => setTimeout(r, 900));
            }
          }

          if (geminiJson) break;
        }

        if (!geminiJson) {
          const msg =
            lastStatus === 503 || lastStatus === 429
              ? `Gemini 서버가 일시적으로 혼잡합니다 (${lastStatus}). 잠시 후 다시 [2단계: 이 격자에 AI 텍스트 채우기]를 눌러주세요.`
              : `Gemini API 오류 (${lastStatus}): ${lastErrText.slice(0, 200)}`;
          return jsonResponse({ error: msg }, 503);
        }

        const rawText = geminiJson.candidates?.[0]?.content?.parts?.[0]?.text || "";
        if (!rawText) {
          return jsonResponse({ error: "Gemini 응답이 비어 있습니다." }, 502);
        }

        const rawJson = JSON.parse(stripMarkdownFences(rawText));
        const parsed = isFillGrid
          ? assembleLockedGridPage(body.lockedTables!, rawJson as FillGridResult, body.margins_mm, body.orientation)
          : normalizePageIR(rawJson);
        logEvent("info", "analyze_success", {
          model: usedModel,
          mode: isFillGrid ? "fill_grid" : "ai_only",
          pageIndex: body.pageIndex ?? 0,
          elapsedMs: Date.now() - started,
        });
        return jsonResponse({ ok: true, model: usedModel, mode: isFillGrid ? "fill_grid" : "ai_only", page: parsed });
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        logEvent("error", "analyze_exception", { message });
        return jsonResponse({ error: `분석 처리 중 오류: ${message}` }, 500);
      }
    }

    return env.ASSETS.fetch(request);
  },
};
