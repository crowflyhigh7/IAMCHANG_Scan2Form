export interface Env {
  ASSETS: Fetcher;
  GEMINI_API_KEY?: string;
  GEMINI_MODEL?: string;
}

interface AnalyzeRequestBody {
  imageBase64?: string;
  mimeType?: string;
  pageIndex?: number;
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
1. col_widths_pct 배열의 합은 정확히 100이 되어야 하며, 표의 실제 가로 비율을 충실히 반영하세요. 불필요한 미세 열 쪼개기는 피하되, 병합 구조(결재란: 결재/담당/과장/전무/사장, 상하 다른 열 분할)를 수용할 수 있는 최소 공통 열 그리드를 사용하세요.
2. row_heights_mm는 각 행의 실제 세로 높이(mm)를 반영하세요(예: 사유 입력 큰 칸은 65~90mm, 하단 서명/제출 칸은 35~55mm).
3. 모든 셀은 row, col, rowspan, colspan이 겹치지 않고 전체 그리드를 빈틈없이 채워야 합니다. 빈 셀도 lines: [] 로 포함하세요.
4. 줄별(lines) 스타일을 매우 정확하게 분리하세요:
   - 큰 제목(예: "결 근 계")은 font_size_pt: 22~26, bold: true, underline: true(밑줄이 있는 경우).
   - 한 셀 안에 여러 줄이 있고 크기가 다르면(예: 하단 칸 본문 10.5pt + 마지막 줄 "동우교통주식회사 대표이사 귀하" 14~16pt bold), 각 줄을 별도 line 객체로 넣고 줄 사이 넓은 간격은 space_before_pt(예: 12~24)로 표현하세요.
   - 양식 내 기입용 빈칸("위와 같이          하겠기에", "20    년    월    일")은 띄어쓰기 공백을 그대로 유지하세요.
   - 직인 표시 "(인)", 체크박스 "☐"/"☑"도 빠뜨리지 마세요.
5. 배경색이 흰색이면 bg_color_hex는 null로, 회색/연한 색 음영이 있으면 6자리 HEX(예: "EAECEF")로 지정하세요.`;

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

      const model = env.GEMINI_MODEL || "gemini-2.5-flash";
      const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(
        model,
      )}:generateContent?key=${encodeURIComponent(apiKey.trim())}`;

      const started = Date.now();
      try {
        const geminiRes = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            systemInstruction: {
              parts: [{ text: SYSTEM_PROMPT }],
            },
            contents: [
              {
                role: "user",
                parts: [
                  {
                    text: `이 스캔 문서 페이지(pageIndex=${body.pageIndex ?? 0})의 레이아웃, 병합 셀, 줄별 폰트 크기/굵기/밑줄/정렬/여백, 테두리를 정밀하게 JSON으로 추출하세요.`,
                  },
                  {
                    inlineData: {
                      mimeType,
                      data: imageBase64,
                    },
                  },
                ],
              },
            ],
            generationConfig: {
              temperature: 0.1,
              responseMimeType: "application/json",
            },
          }),
        });

        if (!geminiRes.ok) {
          const errText = await geminiRes.text();
          logEvent("error", "gemini_api_error", { status: geminiRes.status, errText: errText.slice(0, 300) });
          return jsonResponse(
            { error: `Gemini API 오류 (${geminiRes.status}): ${errText.slice(0, 200)}` },
            502,
          );
        }

        const geminiJson = (await geminiRes.json()) as {
          candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
        };
        const rawText = geminiJson.candidates?.[0]?.content?.parts?.[0]?.text || "";
        if (!rawText) {
          return jsonResponse({ error: "Gemini 응답이 비어 있습니다." }, 502);
        }

        const parsed = JSON.parse(stripMarkdownFences(rawText));
        logEvent("info", "analyze_success", {
          model,
          pageIndex: body.pageIndex ?? 0,
          elapsedMs: Date.now() - started,
        });
        return jsonResponse({ ok: true, model, page: parsed });
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        logEvent("error", "analyze_exception", { message });
        return jsonResponse({ error: `분석 처리 중 오류: ${message}` }, 500);
      }
    }

    return env.ASSETS.fetch(request);
  },
};
