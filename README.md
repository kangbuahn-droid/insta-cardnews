# insta-cardnews → 쇼핑쇼츠 봇

텔레그램으로 상품 영상과 물품명을 보내면, 그 물품을 재미있게 소개하는 세로 쇼츠(1080×1920)를
내레이션·자막까지 넣어 만들고, 플랫폼별 설명글과 함께 텔레그램으로 돌려주는 봇입니다.
업로드는 사람이 각 앱에서 직접 합니다(자동 업로드 없음). 코드는 주로 `app/shorts.py`.

## 쇼핑쇼츠 만들기

```
텔레그램: 영상 1~3개(여러 개는 앨범으로 한 번에) + 설명란
          1줄 물품명 / 둘째 줄부터 강조할 점(선택) / 숫자만 쓴 줄 = 프로필 링크 번호. 영상 하나당 20MB까지
  → 영상 장면 사진(최대 40장)을 AI(Claude)가 보고 대본·첫 화면 문구·설명글을 한 번에 씀
  → 대본 확인: [✅ 영상 만들기] [🔇 원본 소리 없이 만들기] [✏️ 고치기(답장)] [🔄 다른 버전]   (완성 길이·예상 내레이션 길이도 표시)
  → ✅: 줄마다 타입캐스트 내레이션(내레이터 한 명, 처음 고른 목소리 고정) → 영상 합성
  → 완성본 + 커버 이미지 + 복사용 제목 + 인스타·페이스북·틱톡·유튜브 쇼츠 설명글 + 유튜브 제목·고정 댓글
```

영상 규칙(사용자와 정한 것):

- **원본 그대로**: 영상 1개이고 35초 이하면 자르지 않고 그대로 씁니다. 여러 개거나 길면 AI가 구간을 골라 25~35초로 이어 붙입니다.
- **원본 속 글자**: 작은 자막은 그대로 둡니다(흐림 처리는 `SHORTS_BLUR_TEXT=1` 일 때만). 화면 30% 넘게 덮는 큰 글자 장면만 그 구간을 뺍니다.
- **길이 맞춤**: 완성 길이 = 영상 길이(끝 장면 멈춤 없음). 내레이션은 영상 끝 약 0.8초 전에 끝나고, 길면 최대 1.25배 빠르게, 그래도 길면 중간 줄을 뺍니다.
- **첫 화면**: 위쪽에 흰 질문 1줄 + 빨간 펀치라인 1줄을 크게. 커버 이미지는 따로 보냅니다.
- **마지막 멘트**: 늘 "제품 링크가 궁금하시다면 댓글에 ○○ 남겨주세요"(○○ = 제품 관련 쉬운 단어).
- **화면**: 자막은 인스타·페이스북·틱톡 버튼을 피한 위치, 왼쪽 위 작은 "광고" 글자(배경 없음), 원본 소리 작게(🔇 버튼이면 원본 소리 없이 내레이션만).
- **배경음악**: 프로그램이 직접 작곡(저작권 걱정 없음). AI가 제품에 맞게 밝고 경쾌 / 통통 튀는 / 편안한 로파이 중 고르고, 내레이션이 나올 때는 자동으로 더 작아지며 영상 끝에 맞춰 사라집니다. 끄려면 `SHORTS_MUSIC=off`.
- **설명글**: 맨 위 쿠팡 파트너스 고지 → 후킹 질문 → 공감 → 해결 → 제품명 → ✓특징 → 추천 → 구매 안내(댓글 단어·프로필 링크 번호·팔로우) → @계정 → 해시태그.
  유튜브는 제목에 `#shorts`, 구매 안내는 고정 댓글·채널 프로필 링크로, 고정 댓글 문구(쿠팡 링크 자리)를 따로 줍니다.

## 샤오홍슈 중국어 검색어

영상 없이 상품 제목만 붙여넣거나 `/cn 상품제목` → 샤오홍슈(小红书)에서 그 상품이 잘 나오는 중국어 검색어
(대표 1개 + 대안 2~3개, 한국어 뜻, 팁)를 답합니다. 코드는 `app/xhs.py`.

## 텔레그램 명령

| 명령 | 하는 일 |
| --- | --- |
| `/help` | 쓰는 법 |
| `/make 번호` | 그 번호 대본 다시 받기 |
| `/narrator` | 내레이터 목소리를 다음 영상부터 새로 고르기 (완성본의 🎙 버튼도 같음) |
| `/handle 아이디` | 설명 맨 끝 계정 아이디 (기본 `@monbang_gu`) |
| `/linkno 쇼츠번호 링크번호` | 설명의 "프로필 링크 👉 ○번 검색" 번호 넣고 설명글 다시 받기 |
| `/cn 상품제목` | 샤오홍슈 중국어 검색어 |
| `/status`, `/health`, `/version` | 서버 상태·저장공간·적용된 버전 |

## 자동으로 하는 일

- **매일 오전 9시**: "정상 작동 중" 알림, 저장공간 확인, 기록 백업 전송, 30일 지난 파일 정리
- **5분마다**: GitHub `main` 에 새 코드가 있으면 서버가 받아서 다시 시작(영상 만드는 중이면 끝날 때까지 미룸)

## 비용 (대략)

- 쇼츠 1편: Claude 대본 1~2회 약 300~500원 + 타입캐스트 약 200글자. ✏️/🔄 를 누르면 대본 비용이 한 번 더.
- 샤오홍슈 검색어: 1회 몇십 원 수준.
- 서버(Lightsail)는 월 고정.

## 폴더 구조

| 경로 | 역할 |
| --- | --- |
| `main.py` | 시작점. 설정 점검 후 봇 실행 |
| `app/shorts.py` | **쇼핑쇼츠 전부**: 영상 받기 → 장면 보기 → 대본 → 목소리 → 합성(ffmpeg) → 전달 |
| `app/xhs.py` | 샤오홍슈 중국어 검색어 |
| `app/commands.py` | 텔레그램 명령·버튼·메시지 처리 |
| `app/llm.py` | Claude 호출 공통(`ask_json`, 사진 첨부, 스키마가 크면 일반 JSON 으로 재시도) |
| `app/voice.py` | 타입캐스트 목소리 |
| `app/telegram.py` | 텔레그램 보내기·받기 |
| `app/maintenance.py` | 매일 정리·백업·상태 알림 |
| `app/common.py`, `app/config.py`, `app/db.py` | 공통 도구·설정·기록(SQLite) |
| 나머지 `app/*.py`, `channels/`, `templates/`, `music/`, `examples/` | 예전 육아썰 카드뉴스 기능(아래) |
| `scripts/` | 서버 자동 업데이트 |
| `tests/` | 기본 동작 점검(GitHub Actions 에서 PR·main 마다 실행) |

## 설정 (`.env`)

꼭 필요한 것: `ANTHROPIC_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TYPECAST_API_KEY`.
쇼핑쇼츠 세부 설정(`SHORTS_*`)은 `.env.example` 설명을 보세요.
`.env` 를 고친 뒤에는 서버에서 `sudo docker compose up -d --force-recreate` 로 다시 시작합니다.
채팅에 API 키·토큰을 붙여넣지 마세요. 봇이 키처럼 보이는 메시지는 처리하지 않고 경고합니다.

## 서버

AWS Lightsail(시드니) 에서 docker compose 로 돌아갑니다.

```bash
cd ~/insta-cardnews
bash scripts/auto-update.sh                 # 새 코드 바로 적용
sudo docker compose logs -f --tail 50       # 기록 보기
```

자동 업데이트를 처음 켤 때 한 번만: `bash scripts/install-auto-update.sh` (기록: `~/insta-auto-update.log`)

## 내 컴퓨터에서 점검

```bash
pip install -r requirements.txt
python -m pytest tests
```

## (예전 기능, 중단됨) 육아 공감썰 카드뉴스

2026-12-02 쇼핑쇼츠로 바꾸면서 멈춘 기능입니다. 코드는 남아 있고 명령도 동작합니다.
`/collect`(이야기 후보 받기), `/tip 주제`, `/style`, `/voice`, `/voicepin`, `/report`, `/igcheck`, `/whereami`,
자동 게시(`.env` 의 `DELIVERY_ONLY=off` 일 때 `/auto`, `/pause`, `/resume`, `/retry`, `/youtube`, `/ytauto`).
관련 코드: `app/pipeline.py`(만들기 흐름), `planner.py`, `writer.py`, `images.py`, `renderer.py`, `reels.py`, `music_gen.py`,
`posting.py`, `instagram.py`, `youtube.py`, `storage.py`, `performance.py`, `collector.py`, `ingest.py`, `channels/`, `templates/`.
카드 디자인 미리 보기: `playwright install chromium` 후
`python main.py preview --script examples/sample_parenting.json --channel parenting`.
