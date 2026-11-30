# insta-cardnews

블라인드 등 커뮤니티 글을 AI로 재구성해 인스타그램 카드뉴스(캐러셀)로 만들고, 텔레그램 승인 후 예약 시간에 자동 게시하는 프로그램입니다.

```
글 접수(텔레그램 붙여넣기 / inbox 폴더) → Claude로 슬라이드 작성 → 1080×1350 이미지 렌더
  → 텔레그램 미리보기 [승인/지금 게시/재작성/폐기] → 예약 시간에 Instagram Graph API로 게시
```

## 폴더 구조

| 경로 | 역할 |
| --- | --- |
| `channels/*.yaml` | 채널 설정(말투, 게시 시간, 해시태그, 인스타 계정). 파일 하나 = 채널 하나 |
| `templates/<이름>/card.html` | 카드 디자인(HTML/CSS). 디자인 수정은 여기만 고치면 됨 |
| `app/writer.py` | Claude로 원문 → 슬라이드 JSON 재구성 |
| `app/renderer.py` | HTML 템플릿 → JPEG |
| `app/telegram.py` | 검수 봇 |
| `app/instagram.py` | 캐러셀 게시, 토큰 자동 갱신 |
| `app/pipeline.py` | 단계 연결, 예약 게시 |
| `inbox/<채널>/` | 여기에 `.txt`/`.json` 글을 넣으면 1분 안에 접수 |

## 처음 준비할 것 (한 번만)

### 1. 인스타그램 계정
1. 새 인스타 계정 생성 → 설정 > 계정 유형 > **프로페셔널 계정(크리에이터 또는 비즈니스)** 으로 전환
2. [Meta for Developers](https://developers.facebook.com/)에서 앱 생성 → 사용 사례로 **Instagram API (Instagram 로그인 방식)** 추가
3. 앱의 Instagram 설정에서 내 인스타 계정을 테스터로 추가하고 **액세스 토큰 생성** (권한: `instagram_business_basic`, `instagram_business_content_publish`)
4. 생성된 토큰과 인스타 사용자 ID를 `.env`의 `IG_ACCESS_TOKEN`, `IG_USER_ID`에 입력
   - 내 계정에만 올리는 용도라 앱 심사 없이 개발 모드로 사용 가능합니다.
   - 장기 토큰(60일)은 프로그램이 50일마다 자동 갱신합니다.

### 2. 텔레그램 봇
1. 텔레그램에서 `@BotFather` → `/newbot` → 토큰을 `TELEGRAM_BOT_TOKEN`에 입력
2. 만든 봇에게 아무 메시지나 보낸 뒤 `https://api.telegram.org/bot<토큰>/getUpdates` 에서 `chat.id` 를 찾아 `TELEGRAM_CHAT_ID`에 입력 (이 채팅방 메시지만 처리합니다)

### 3. 이미지 저장소 (Cloudflare R2)
인스타 API는 공개 URL의 이미지만 받습니다.
1. Cloudflare R2 버킷 생성 → 설정에서 **Public access(r2.dev)** 켜기 → 주소를 `PUBLIC_BASE_URL`에
2. R2 API 토큰 생성 → `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_ENDPOINT_URL`에 입력

### 4. Claude API 키
[console.anthropic.com](https://console.anthropic.com)에서 키 발급 → `ANTHROPIC_API_KEY`

## 실행

### 내 Windows 컴퓨터에서
1. [Python 3.12](https://www.python.org/downloads/) 설치 (설치 첫 화면에서 **Add python.exe to PATH** 체크)
2. 이 저장소를 ZIP으로 내려받아 압축 해제 (또는 `git clone`)
3. `setup.bat` 더블클릭 → 설치 후 메모장이 열리면 키 값 입력·저장
4. `preview.bat` 으로 카드 디자인 확인 (선택)
5. `start.bat` 더블클릭 → 창이 열려 있는 동안 봇이 동작

컴퓨터가 절전 모드로 들어가면 멈추니, 설정 → 전원에서 절전을 '안 함'으로 두세요.

### 서버
```bash
cp .env.example .env   # 값 채우기
docker compose up -d --build
docker compose logs -f
```
작은 VPS(1 vCPU, 1~2GB RAM)면 충분합니다.

### 로컬에서 카드만 미리 보기
```bash
pip install -r requirements.txt && playwright install chromium
python main.py preview --script examples/sample_script.json   # AI 없이 디자인 확인
python main.py preview examples/sample_post.txt               # AI 작성까지 (API 키 필요)
```
이미지는 `data/images/` 에 저장됩니다.

## 사용법

**글 보내기**: 텔레그램 봇에 블라인드 글을 붙여넣어 보냅니다.
```
제목 한 줄
본문...
---
댓글1
댓글2
```
다른 채널에 넣으려면 첫 줄에 `#채널이름`. 또는 같은 형식의 `.txt`나 JSON(`title`, `body`, `comments`, `url`)을 `inbox/blind/`에 넣어도 됩니다.

**검수**: 미리보기 아래 버튼
- ✅ 승인(예약): `schedule`의 다음 게시 시간에 올라감 (승인된 순서대로 한 슬롯에 1개)
- 🚀 지금 게시
- ✏️ 재작성: 봇 메시지에 답장으로 수정 요청("표지를 더 짧게" 등)
- 🗑 폐기

`/status` 로 대기열 확인.

## AI 뉴스 채널 (자동 수집)
`channels/ai_news.yaml`의 `sources`에 있는 RSS에서 매일 `collect_at`(기본 06:30)에 최근 기사를 모읍니다. AI가 그중 `per_collect`개(기본 3개)를 골라 카드뉴스로 만들고, 텔레그램으로 검수 요청을 보내요. 승인하면 08:00, 12:30, 19:00에 하나씩 올라갑니다.

- 텔레그램 `/collect` : 지금 바로 수집
- 서버에서 `python main.py collect ai_news` : 어떤 기사가 뽑히는지만 확인(카드는 안 만듦)
- 피드 주소가 바뀌어 실패하면 텔레그램으로 알려줍니다. `sources`에서 고치거나 빼면 됩니다.
- 캡션 마지막 줄에 출처(매체명)가 자동으로 붙습니다.

## 릴스 (음악 자동)
채널 설정의 `formats: [carousel, reels]`이면 같은 카드로 9:16 세로 영상도 만듭니다. AI가 기사 분위기(upbeat·calm·serious·tense)를 정하고 `music/<분위기>/`에서 곡을 골라 깝니다. 곡 넣는 법은 `music/README.md` 참고.

- 텔레그램 미리보기에 영상도 같이 오고, 승인하면 캐러셀과 릴스가 같은 시간에 올라갑니다.
- 게시가 실패하면 `/retry 글번호`로 다시 시도합니다(이미 올라간 형식은 건너뜀).
- 서버에서는 `insta-cardnews/music/` 폴더에 곡을 넣으면 됩니다.

## 새 채널 추가
1. `channels/blind.yaml` 복사 → `name`, `persona`, `schedule`, `hashtags` 수정
2. 다른 인스타 계정을 쓰면 `instagram.user_id_env`/`token_env`에 새 환경변수 이름을 적고 `.env`에 값 추가
3. 디자인을 바꾸려면 `templates/default`를 복사해 `template:`에 지정

## 운영 원칙
- 원문을 그대로 옮기지 않고 재구성합니다(15자 이하 짧은 인용만). 회사명·실명 등은 AI 단계에서 지우고, 검수 때 한 번 더 확인하세요.
- 하루 1~3개, 좋아요·팔로우 자동화는 하지 않습니다(스팸 판정 방지).


## 성과 리포트와 학습

- 게시 후 7일 동안 6시간마다 게시물 성과(도달·저장·공유·좋아요·댓글·팔로우)를 모읍니다.
- 매주 월요일 오전 9시에 텔레그램으로 주간 리포트가 옵니다. 바로 보려면 봇에 `/report` (기간 지정: `/report 30`).
- 최근 30일 동안 반응 좋았던 주제와 낮았던 주제를 기사 선별 AI에게 알려줘서, 반응 좋은 성격의 기사를 더 고릅니다.
- 점수 = 팔로우×10 + 공유×5 + 저장×4 + 댓글×2 + 좋아요, 도달 1000명당으로 환산.
- 인스타 토큰에 `instagram_business_manage_insights` 권한이 있어야 합니다. 없으면 봇이 오류를 알려주니, Meta 앱의 Instagram API 설정에서 권한을 추가하고 토큰을 다시 생성하세요.


## AI 꿀팁 채널 (ai_tips)

AI 뉴스 대신 지금 켜져 있는 채널입니다. 기사 수집 없이 AI가 매일 06:30에 팁 주제 3개를 기획하고, 카드뉴스와 릴스를 만듭니다.

- 주제 분야는 `channels/ai_tips.yaml` 의 `topics` 에서 고칩니다. 이미 다룬 주제는 피합니다.
- 원하는 주제로 바로 만들기: 텔레그램에 `/tip 미드저니로 제품 사진 찍는 프롬프트`
- 각 팁에는 복사해서 쓰는 프롬프트 상자가 들어갑니다.
- 그림: 표지와 핵심 팁에는 주제 느낌의 AI 그림, 이미지 생성 팁에는 **슬라이드에 적힌 프롬프트로 실제로 만든 결과**가 들어갑니다.
- 그림을 쓰려면 `.env` 에 `OPENAI_API_KEY` 를 넣으세요(platform.openai.com > API keys, 결제 수단 등록 필요). 장당 약 $0.04, 게시물당 최대 4장(`IMAGE_MAX_PER_POST`). 키가 없으면 그림 없이 디자인만으로 만듭니다.
- AI 뉴스로 돌아가려면 `ai_news.yaml` 의 `enabled` 를 true, `ai_tips.yaml` 을 false 로.

## 자동 업데이트 (서버에서 한 번만)

```
cd ~/insta-cardnews && git stash; git pull && bash scripts/install-auto-update.sh
```

- 이후 5분마다 GitHub 를 확인해서 새 코드가 있으면 받아서 다시 빌드·재시작하고, 텔레그램으로 "새 기능이 적용됐어요"를 보냅니다.
- 서버에서 파일을 직접 고치지 마세요(업데이트 때 치워집니다). 설정은 `.env` 에: 카드 아이디는 `CARD_HANDLE`.
- 기록: `data/auto-update.log`. 끄려면 `crontab -e` 에서 auto-update 줄 삭제.

## 자동 게시 (기본 켜짐)

- 만든 글은 승인 없이 바로 예약되고, 게시 시간(08:00/12:30/19:00)에 자동으로 올라갑니다. 텔레그램엔 "자동 예약 · 오늘 19:00 게시 예정" 미리보기가 옵니다.
- 올리기 싫은 글은 미리보기의 **🗑 취소** 버튼, 고치고 싶으면 **✏️ 재작성**.
- 그림 생성 실패나 릴스 영상 실패가 있는 글은 자동으로 올리지 않고 검수 요청으로 보냅니다.
- 텔레그램 `/auto off` 로 끄면 예전처럼 승인해야 올라가고, `/auto on` 으로 다시 켭니다. (`.env` 의 `AUTO_APPROVE=off` 로 기본값 변경 가능)

## 육아 공감썰 채널 (parenting) — 현재 사용 중

- AI가 매일 06:30에 아이를 키우며 공감할 감성 이야기 3편(감동·공감·유머)을 창작합니다. 등장인물(엄마·아빠·아들·딸·할머니 등)은 이야기마다 다릅니다.
- 모든 카드에 내용에 맞는 간단한 카툰(OpenAI). 이야기마다 등장인물 생김새를 정해 모든 그림에 똑같이 넣습니다.
- 카드 형식: 표지(제목 + 감동썰/유머썰 스티커) → 장면 6~8장(만화 컷 + 서술 + 말풍선) → 댓글 질문(그림 포함).
- 대사는 "엄마: ...", "아들: ..." 형식이면 자동으로 말풍선(어른 왼쪽 흰색, 아이 오른쪽 색). 캡션 끝에 "※ 창작 썰입니다".
- 게시물당 그림 약 8~10장(약 $0.4). 줄이려면 `channels/parenting.yaml` 의 `image_max`.

## 유튜브 쇼츠

- 릴스 영상(1080×1920, 1분 이내)을 그대로 쇼츠로 씁니다. 제목은 표지 제목 + `#Shorts`, 설명은 캡션 + 해시태그, AI 콘텐츠 표시(containsSyntheticMedia) 켬.
- 텔레그램 릴스 미리보기 아래 버튼: **▶️ 유튜브 쇼츠 업로드**(API로 바로 올림), **📥 쇼츠 파일·제목 받기**(직접 앱으로 올릴 때).
- 연결: `.env` 에 `YT_CLIENT_ID`, `YT_CLIENT_SECRET` → 재시작 → 텔레그램 `/youtube` 안내대로.
- 구글 정책상 검수(API 감사)를 받지 않은 프로젝트로 올린 영상은 '비공개'로 잠깁니다. 공개로 올리려면 YouTube API 감사 신청이 필요합니다.
