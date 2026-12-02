# insta-cardnews → 쇼핑쇼츠 봇

**지금 주 기능: 쇼핑쇼츠.** 텔레그램으로 영상 1개와 물품명을 보내면, 그 물품을 재미있게 소개하는
세로 쇼츠(1080×1920)를 자막·목소리·배경음까지 넣어 만들어 줍니다. 코드는 `app/shorts.py`.

```
텔레그램: 영상 1~3개(여러 개는 앨범으로 한 번에) + 설명란에 물품명 (둘째 줄부터 강조할 점, 선택. 영상 하나당 20MB까지)
  → 영상에서 장면 사진 12장 → AI가 보고 대본(후킹 → 불편 상황 콩트 → 해결 → 위트있는 마무리)
  → 대본 확인: [✅ 영상 만들기] [✏️ 고치기(답장)] [🔄 다른 버전]
  → ✅: 줄마다 타입캐스트 내레이션(내레이터 한 명)
        → 완성 25~35초. 영상 1개(35초 이하)는 받은 그대로, 여러 개거나 긴 영상은 AI가 구간을 골라 이어 붙임. 원본에 글자(자막)가 박힌 구간은 빼냄
        → 마지막 멘트는 늘 "제품 링크가 궁금하시다면 댓글에 ○○ 남겨주세요"(○○ = 제품 관련 쉬운 단어) → 자막(인스타·페이스북·틱톡 화면 버튼을 피한 위치) + 위쪽 고정 제목 + 작은 '광고' 표시 + 원본 소리(작게). 배경음악 없음
  → 완성 영상 + 복사용 제목 + 인스타·페이스북·틱톡·유튜브 쇼츠별 설명·해시태그(맨 앞에 쿠팡 파트너스 고지) + 유튜브 제목(#shorts)·고정 댓글 문구 [✏️ 고쳐서 다시] [🎙 내레이터 바꾸기]
```

- 꼭 필요: `.env` 의 `ANTHROPIC_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TYPECAST_API_KEY`
- 내레이터 목소리는 처음 고른 것을 계속 씁니다(채널 목소리). 바꾸려면 완성본의 🎙 버튼이나 `/narrator`.
- 명령: `/help`, `/make 번호`(대본 다시 받기), `/narrator`, `/status`, `/health`, `/version`

---

## (예전 기능) 육아 공감썰 카드뉴스

인스타그램 **육아 공감썰** 카드뉴스와 릴스를 AI로 만들어 주는 텔레그램 봇입니다.
봇은 완성본(카드 사진, 릴스 영상, 복사용 캡션)을 텔레그램으로 보내 주고, **게시는 사람이 인스타 앱에서 직접** 합니다.

```
텔레그램 /collect
  → 인터넷의 실제 육아 경험담 검색(블로그·커뮤니티·유튜브 제목 등) → 새로 쓴 이야기 후보 3개 → 번호 고르기
  → 대본 작성 → AI 대본 검토(맞춤법·말풍선 수·앞뒤 모순 고침)
  → 대본을 텔레그램으로 확인: [✏️ 고치기](답장으로 요청) 또는 [✅ 그림 만들기]
  → ✅ 를 누른 뒤에만: 장면마다 그림(OpenAI) → 카드 이미지(1080×1350) → 릴스 영상(1080×1920, 직접 작곡한 음악)
  → 텔레그램으로 전달: ① 카드 사진 ② 릴스 영상 ③ 복사용 캡션 ④ 쇼츠 제목 [다시 쓰기] [버리기]
```

## 텔레그램 명령

| 명령 | 하는 일 |
| --- | --- |
| `/collect` | 실제 경험담을 참고한 이야기 후보 3개 받기 → 번호 고르기 |
| `/tip 주제` | 그 주제로 후보 3개 받기 (예: `/tip 첫 등원날 아빠의 눈물`) |
| `/style` | 연필 스케치 등 다른 그림체 샘플 받고 고르기 (`/style 글번호` 면 그 글 장면으로) |
| 긴 글 붙여넣기 | 그 글을 재료로 1편 만들기 (첫 줄 = 제목) |
| `/status` | 만든 글 현황 |
| `/health` | 서버 상태·저장공간 |
| `/version` | 지금 적용된 버전 |
| `/report` | 최근 7일 인스타 성과 (`/report 30` 처럼 기간 지정) |
| `/igcheck` | 인스타 연결 점검 |
| `/whereami` | 봇이 돌고 있는 서버 정보 |
| `/voice 글번호` | 그 글의 릴스에 등장인물 목소리를 입힌 샘플 받기 (타입캐스트) |
| `/voicepin 글번호` | 마음에 든 목소리 배역 고정 |
| `/help` | 명령 목록 |

받은 완성본이 마음에 안 들면 **✏️ 다시 쓰기**를 누르고, 봇 메시지에 답장으로 원하는 점("표지를 더 짧게" 등)을 보내면 반영해서 다시 만듭니다.

## 자동으로 하는 일

- **매일 오전 9시**: "정상 작동 중" 알림, 서버 저장공간 확인, 게시 기록 백업 파일 전송, 30일 지난 그림·영상 정리
- **매주 월요일 오전 9시**: 주간 성과 리포트
- **5분마다**: GitHub `main` 에 새 코드가 있으면 서버가 받아서 다시 시작하고 텔레그램으로 알림 (영상 만드는 중이면 끝날 때까지 미룸)

## 폴더 구조

| 경로 | 역할 |
| --- | --- |
| `main.py` | 시작점. 설정 점검 후 봇 실행 |
| `channels/parenting.yaml` | 지금 쓰는 채널 설정(말투, 이야기 규칙, 해시태그, 그림체) |
| `channels/archive/` | 예전에 쓰던 채널(꺼져 있음) |
| `templates/<이름>/card.html` | 카드 디자인. 육아 채널은 `story` |
| `app/pipeline.py` | 만들기 흐름: 대본 → 그림 → 카드 → 릴스 → 전달 |
| `app/commands.py` | 텔레그램 명령·버튼 처리 |
| `app/planner.py` | AI 주제 기획 |
| `app/writer.py` | AI 대본 작성·검토 |
| `app/llm.py` | Claude 호출 공통 함수 |
| `app/images.py` | 장면 그림 생성(OpenAI, 또는 Gemini) |
| `app/renderer.py` | HTML 디자인 → JPEG |
| `app/reels.py`, `app/music_gen.py` | 릴스 영상 만들기, 배경음악 직접 작곡 |
| `app/voice.py` | 릴스 목소리(타입캐스트). 지금은 꺼짐 |
| `app/telegram.py` | 텔레그램 보내기·받기 |
| `app/maintenance.py` | 매일 정리·백업·상태 알림 |
| `app/performance.py` | 인스타 성과 모으기·리포트 |
| `app/posting.py` | 자동 게시(인스타·유튜브). 지금은 꺼짐 |
| `app/instagram.py`, `app/youtube.py`, `app/storage.py` | 인스타·유튜브·이미지 저장소 연결(자동 게시·성과 리포트용) |
| `app/collector.py`, `app/ingest.py` | RSS 기사 수집(예전 뉴스 채널), `inbox/` 폴더 글 접수 |
| `scripts/` | 서버 자동 업데이트 |
| `tests/` | 기본 동작 점검 |

## 설정 (`.env`)

꼭 필요한 것은 3개뿐입니다. 나머지는 `.env.example` 설명을 보세요.

- `ANTHROPIC_API_KEY`: Claude API 키 (대본 작성)
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`: 텔레그램 봇과 내 채팅방 (이 채팅방 메시지만 처리합니다)
- 있으면 좋은 것: `OPENAI_API_KEY`(장면 그림, 없으면 그림 없이 디자인만), `CARD_HANDLE`(카드에 찍히는 인스타 아이디), `IG_USER_ID`·`IG_ACCESS_TOKEN`(성과 리포트)

`.env` 를 고친 뒤에는 서버에서 `sudo docker compose up -d --force-recreate` 로 다시 시작합니다.

## 서버

AWS Lightsail(시드니) 에서 docker compose 로 돌아갑니다.

```bash
cd ~/insta-cardnews
bash scripts/auto-update.sh                 # 새 코드 바로 적용
sudo docker compose logs -f --tail 50       # 기록 보기
```

자동 업데이트를 처음 켤 때 한 번만: `bash scripts/install-auto-update.sh` (기록: `~/insta-auto-update.log`)

## 내 컴퓨터에서 카드만 미리 보기

```bash
pip install -r requirements.txt && playwright install chromium
python main.py preview --script examples/sample_parenting.json --channel parenting   # AI 없이 디자인 확인
python -m pytest tests                                                              # 기본 동작 점검
```
이미지는 `data/images/` 에 저장됩니다.

## 꺼 둔 기능 다시 켜기

| 기능 | 켜는 법 |
| --- | --- |
| 인스타·유튜브 자동 게시 | `.env` 에 `DELIVERY_ONLY=off` (+ `IG_*`, `S3_*`, `PUBLIC_BASE_URL`, 유튜브는 `YT_CLIENT_ID/SECRET`). 켜면 검수 버튼과 `/auto`, `/pause`, `/resume`, `/retry`, `/youtube`, `/ytauto` 가 생깁니다. 기본은 게시 멈춤 상태라 `/resume` 을 해야 올라갑니다 |
| 릴스 목소리 | `channels/parenting.yaml` 의 `extra.voice: true` + `.env` 의 `TYPECAST_API_KEY` |
| 매일 자동 작성 | `channels/parenting.yaml` 의 `collect_at: ["06:30"]` |
| 예전 채널 | `channels/archive/README.md` 참고 |

## 운영 원칙

- 모든 이야기는 창작이고 캡션 끝에 "※ 창작 썰입니다"를 붙입니다.
- 좋아요·팔로우 자동화는 하지 않습니다(스팸 판정 방지).
- 채팅에 API 키·토큰을 붙여넣지 마세요. 봇이 키처럼 보이는 메시지는 처리하지 않고 경고합니다.
