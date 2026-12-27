# Scan2Form

스캔 PDF 및 이미지(거래명세서, 인보이스, 결근계, 신청서 등)를 실무에서 바로 편집 가능한 `.xlsx` / `.docx` 파일로 복원하는 웹 애플리케이션입니다.

## 1) Cloudflare 24/7 서버리스 버전 (`cloudflare-app/` — 권장)
- **URL:** `https://scan2form.iamchang.me` (터미널 실행 없이 24시간 동작)
- **구조:** Cloudflare Workers (TypeScript + Static Assets) + Gemini 2.5 Flash API + 브라우저 내 `ExcelJS` / `docx` 네이티브 생성
- **특징:**
  - 줄별 폰트 크기·굵기·밑줄·정렬·여백, 표 병합 구조, `(인)`·체크박스 정밀 복원
  - 변환 전 출력 형식 선택 (`Excel + Word 모두` / `Excel (.xlsx)만` / `Word (.docx)만`)
  - 좌우 분할 검수 + **좌우 동시 확대/축소** + 줄 단위 인라인 수정 후 즉시 다운로드

### 서버 API 키 등록 (최초 1회)
```powershell
cd cloudflare-app
npx wrangler secret put GEMINI_API_KEY
```
*(또는 웹 화면 우측 상단 `[API 키 설정]`에서 브라우저에만 저장해 바로 사용할 수 있습니다.)*

---

## 2) 로컬 CPU 전용 버전 (`src/scan2form/` — Zero External API)

## 핵심 특징 (CPU 전용 경량 아키텍처)
- **Zero External API & No GPU Required:** `RapidOCR (ONNX Runtime CPU)` + `OpenCV` + `PyMuPDF` 기반으로 낮은 메모리에서도 안정적으로 동작합니다.
- **Stage 1 (전처리):** 300 DPI PDF 렌더링, 기울기 보정(Deskew), 그림자·조명 균일화.
- **Stage 2 (레이아웃 & OCR):** 형태학(Morphology) 기반 표 격자·병합 셀(`rowspan`/`colspan`) 검출, 한국어/영문/숫자 OCR, 도장(직인) 그래픽 검출. (선택 옵션 `--use-vlm`으로 로컬 Ollama CPU VLM 보정 지원)
- **Stage 3 (스타일 추출):** 셀 배경색·글자색 샘플링, 4면 테두리(두께/스타일/색상) 판별, 폰트 크기·굵기·정렬 추정, 도장 투명 PNG 추출.
- **Stage 4 (오피스 재조립):**
  - **Excel (`.xlsx`):** 표 간 미세 열 어긋남을 통합하는 **열 자동 정렬(Column Snapping)**, 병합 셀, 숫자/금액 네이티브 타입(`#,##0`) 적용.
  - **Word (`.docx`):** 한글 `맑은 고딕`(`w:eastAsia`) 설정, 네이티브 표·병합·음영·테두리, 좌우 나란히 배치 영역의 투명 표 구성.
- **Phase 3 웹앱:** FastAPI 단일 워커 비동기 큐 + 좌우 분할 검수 UI(원본 확대/축소, 셀 인라인 수정 후 `.xlsx`/`.docx` 즉시 재생성 및 다운로드).

---

## 설치 및 실행

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### 1) 웹앱 실행 (로컬)
```powershell
.\scripts\start_webapp.ps1
# 브라우저에서 http://127.0.0.1:8000 접속
```

### 2) Cloudflare Tunnel 연동 (`https://scan2form.iamchang.me`)
Python 네이티브 바이너리(`OpenCV`, `ONNX Runtime`)는 Cloudflare Workers/Pages에서 직접 실행되지 않으므로, 로컬 PC에서 웹앱을 실행하고 Cloudflare Tunnel로 도메인을 연결합니다.

1. 터미널 1에서 웹앱 실행:
   ```powershell
   .\scripts\start_webapp.ps1
   ```
2. 터미널 2에서 Cloudflare Tunnel 최초 인증 및 실행:
   ```powershell
   .\scripts\setup_cloudflare_tunnel.ps1
   ```
   (최초 1회 브라우저에서 Cloudflare 로그인 후 `iamchang.me` 도메인을 승인하면 이후 `https://scan2form.iamchang.me`로 바로 접속됩니다.)

### 3) CLI 변환 실행
```powershell
.venv\Scripts\python.exe -m scan2form.cli tests/sample_invoice.png --out output_demo --format both --save-ir --debug
```

## 테스트
```powershell
.venv\Scripts\python.exe -m pytest -v
```
