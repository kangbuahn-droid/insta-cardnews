"""텔레그램으로 받은 명령·버튼·글을 처리한다.

★ 지금 주 기능: 쇼핑쇼츠(app/shorts.py). 영상 + 설명란에 물품명 → 대본 확인 → 완성 영상.
  버튼 [✅ 영상 만들기 smake] [🔇 원본 소리 없이 smute / 🔊 sunmute] [✏️ 고치기 sfix(답장)] [🔄 다른 버전 sredo] [🎙 내레이터 바꾸기 snarr]
  설명 없이 영상만 오면 물품명을 물어보고, 다음에 오는 글을 물품명으로 쓴다.
아래는 예전 육아썰툰 기능(명령은 남아 있지만 /help 에는 안 보임):

- 명령은 COMMANDS 표에 있다(/collect, /tip, /status, /health ...). /help 로 목록을 볼 수 있다.
- 버튼: 후보 [1번][2번][3번][다른 후보] → 대본 [✅ 그림 만들기][✏️ 고치기(답장)][🗑 버리기]
  완성본 [다시 쓰기] → 답장으로 받은 요청을 반영해 대본부터 다시, [버리기]. 그림체 [0번~3번](/style)
  자동 게시 모드(DELIVERY_ONLY=off)일 때만: [승인] [지금 게시] [유튜브 쇼츠 업로드]
- 명령이 아닌 긴 글은 새 이야기 재료로 접수한다(첫 줄 = 제목, '---' 아래 = 댓글, 첫 줄에 '#채널이름' 으로 채널 지정).
"""
from __future__ import annotations

import json
import re

from . import db, images as imagegen, instagram, links, maintenance, performance, posting, shorts, telegram, voice, xhs, youtube
from .common import CHANNELS, background
from .config import DATA_DIR
from .pipeline import (ai_animation, animation_for, more_candidates, offer_candidates, pick_candidate, prepare, produce, revise,
                       style_sample, voice_sample)


def handle_updates() -> None:
    for u in telegram.get_updates(wait=2 if _albums else 25):  # 앨범을 모으는 중이면 짧게 기다린다
        if "callback_query" in u:
            _handle_button(u["callback_query"])
        elif "message" in u:
            _handle_message(u["message"])
    flush_albums()


# ---------- 영상 앨범(영상 2~3개를 한 번에) ----------
# 텔레그램은 앨범의 영상을 한 개씩 따로 보낸다(같은 media_group_id, 설명은 보통 한 개에만).
# 모아 두었다가 마지막 영상이 온 뒤 2초 넘게 더 안 오면 한 묶음으로 접수한다.
_albums: dict[str, dict] = {}


def _album_add(group: str, info: dict, caption: str) -> None:
    import time
    a = _albums.setdefault(group, {"items": [], "caption": ""})
    a["items"].append(info)
    a["caption"] = a["caption"] or caption
    a["ts"] = time.time()


def flush_albums(force: bool = False) -> None:
    import time
    for group, a in list(_albums.items()):
        if force or time.time() - a["ts"] >= 2:
            del _albums[group]
            if a.get("photos"):  # 상품 사진 여러 장 → 검색어
                _photo_search(a["items"], a["caption"])
            else:
                _accept_video(a["items"], a["caption"])


def _photo_in(msg: dict) -> str | None:
    """상품 사진(file_id). 텔레그램 '사진'은 늘 jpeg. 파일로 보낸 jpeg 도 받는다."""
    if msg.get("photo"):
        return msg["photo"][-1]["file_id"]  # 가장 큰 크기
    doc = msg.get("document") or {}
    if doc.get("mime_type") in ("image/jpeg", "image/jpg"):
        return doc["file_id"]
    return None


def _photo_search(photos: list[str], caption: str) -> None:
    telegram.send_text(f"🔎 사진 {len(photos)}장 보고 더우인·샤오홍슈 검색어 찾는 중… (10~20초)")
    xhs.reply_in_background(caption, photos)


# ---------- 버튼 ----------

def _busy(cb: dict) -> None:
    telegram.answer_callback(cb["id"], "다른 작업 중이에요. 끝나면 다시 눌러 주세요.")


def _handle_button(cb: dict) -> None:
    action, _, raw_id = cb.get("data", "").partition(":")
    if action == "noop" or not raw_id.isdigit():
        telegram.answer_callback(cb["id"], "")
        return
    msg_id = cb["message"]["message_id"]
    # 글번호가 아닌 버튼: 이야기 후보 고르기, 그림체 고르기
    if action in ("pick1", "pick2", "pick3"):
        n = int(action[-1])
        if not background("대본 쓰기", lambda: pick_candidate(int(raw_id), n)):
            return _busy(cb)
        telegram.answer_callback(cb["id"], f"{n}번으로 대본을 쓸게요")
        telegram.clear_buttons(msg_id, f"✅ {n}번 선택 · 대본 쓰는 중(2~4분)")
        return
    if action == "more":
        if not background("이야기 후보", lambda: more_candidates(int(raw_id))):
            return _busy(cb)
        telegram.answer_callback(cb["id"], "다른 후보를 찾는 중이에요")
        telegram.clear_buttons(msg_id, "🔄 다른 후보 찾는 중(2~4분)")
        return
    if action == "style":
        names = list(imagegen.styles(next(iter(CHANNELS.values()))))
        i = int(raw_id)
        if i < len(names):
            for ch in CHANNELS.values():
                db.kv_set(f"image_style:{ch.name}", names[i])
            telegram.answer_callback(cb["id"], f"{names[i]} 로 바꿨어요")
            telegram.clear_buttons(msg_id, f"✅ 그림체: {names[i]}")
            telegram.send_text(f"🎨 다음 글부터 그림체를 '{names[i]}'(으)로 그려요. 바꾸려면 /style")
        return
    post_id = int(raw_id)
    row = db.get(post_id)
    if not row:
        telegram.answer_callback(cb["id"], "없는 글이에요")
        return
    if action in ("smake", "sfix", "sredo", "snarr", "smute", "sunmute"):
        return _shorts_button(cb, action, post_id, row)
    if action == "rewrite":
        telegram.answer_callback(cb["id"], "수정 요청을 답장으로 보내주세요")
        ask = telegram.send_text(
            f"#{post_id} 어떻게 고칠까요? 이 메시지에 답장으로 보내주세요.\n(그냥 다시 쓰려면 '다시'라고 답장)",
            reply_markup={"force_reply": True},
        )
        db.kv_set(f"feedback_msg:{ask['message_id']}", str(post_id))
        telegram.clear_buttons(msg_id, "✏️ 재작성 요청됨")
    elif action == "draw":
        if row["status"] != "script_review":
            telegram.answer_callback(cb["id"], "이미 진행했거나 고치는 중인 대본이에요")
            return
        if not background("그림 만들기", lambda: produce(post_id)):
            return _busy(cb)
        telegram.answer_callback(cb["id"], "그림을 그리기 시작해요")
        telegram.clear_buttons(msg_id, "🎨 그림 그리는 중(3~8분)")
    elif action == "fix":
        telegram.answer_callback(cb["id"], "고칠 내용을 답장으로 보내주세요")
        ask = telegram.send_text(
            f"#{post_id} 어디를 어떻게 고칠까요? 이 메시지에 답장으로 보내주세요.\n"
            "(예: '3장 더 웃기게', '마지막 대사 바꿔줘', 또는 대본을 직접 고쳐서 통째로)",
            reply_markup={"force_reply": True},
        )
        db.kv_set(f"fix_msg:{ask['message_id']}", str(post_id))
        telegram.clear_buttons(msg_id, "✏️ 고치는 중")
    elif action == "discard":
        db.update(post_id, status="discarded", source="{}", script=None)  # 원문은 지움
        telegram.answer_callback(cb["id"], "폐기했어요")
        telegram.clear_buttons(msg_id, "🗑 폐기됨")
    # 아래는 자동 게시 모드에서만 나오는 버튼
    elif action == "approve":
        db.update(post_id, status="approved")
        telegram.answer_callback(cb["id"], "승인했어요. 다음 게시 시간에 올라갑니다.")
        telegram.clear_buttons(msg_id, "✅ 승인됨(예약)")
    elif action == "now":
        if posting.publish_lock.locked():
            telegram.answer_callback(cb["id"], "다른 글을 게시하는 중이에요. 잠시 뒤 다시 눌러 주세요.")
            return
        telegram.answer_callback(cb["id"], "게시를 시작합니다")
        telegram.clear_buttons(msg_id, "🚀 게시 중")
        posting.publish_now(post_id)
    elif action in ("yt", "ytfile"):
        telegram.answer_callback(cb["id"], "유튜브 쇼츠 준비 중…")
        posting.youtube_button(post_id, upload=(action == "yt"))


def _shorts_button(cb: dict, action: str, post_id: int, row) -> None:
    msg_id = cb["message"]["message_id"]
    if action == "smake":
        if row["status"] != "script_review":
            telegram.answer_callback(cb["id"], "이미 만들었거나 만드는 중이에요")
            return
        if not background("쇼츠 만들기", lambda: shorts.produce(post_id)):
            return _busy(cb)
        telegram.answer_callback(cb["id"], "영상을 만들기 시작해요")
        telegram.clear_buttons(msg_id, "🎬 목소리·영상 만드는 중(2~5분)")
    elif action == "sfix":
        telegram.answer_callback(cb["id"], "고칠 내용을 답장으로 보내주세요")
        ask = telegram.send_text(
            f"#{post_id} 어디를 어떻게 고칠까요? 이 메시지에 답장으로 보내주세요.\n"
            "(예: '후킹을 더 웃기게', '아이 대사 하나 더', '마지막 멘트 바꿔줘')",
            reply_markup={"force_reply": True})
        db.kv_set(f"sfix_msg:{ask['message_id']}", str(post_id))
        telegram.clear_buttons(msg_id, "✏️ 고치는 중")
    elif action == "sredo":
        if not background("쇼츠 대본", lambda: shorts.prepare(post_id, other=True)):
            return _busy(cb)
        telegram.answer_callback(cb["id"], "다른 버전으로 다시 써요")
        telegram.clear_buttons(msg_id, "🔄 다른 버전 쓰는 중(1~2분)")
    elif action in ("smute", "sunmute"):  # 원본 소리 빼고(또는 다시 넣고) 만들기. 대본 확인·완성본 어디서든
        mute = action == "smute"
        if not row["script"] or row["status"] == "rendering":
            telegram.answer_callback(cb["id"], "대본이 없거나 지금 만드는 중이에요")
            return
        if not background("쇼츠 만들기", lambda: shorts.produce(post_id, mute=mute)):
            return _busy(cb)
        telegram.answer_callback(cb["id"], "원본 소리 없이 만들어요" if mute else "원본 소리를 넣어 다시 만들어요")
        telegram.clear_buttons(msg_id, "🔇 원본 소리 없이 만드는 중(2~5분)" if mute else "🔊 원본 소리 넣어 만드는 중(2~5분)")
    elif action == "snarr":
        if not row["script"]:
            telegram.answer_callback(cb["id"], "대본이 없는 글이에요")
            return
        if not background("쇼츠 만들기", lambda: shorts.new_narrator(post_id)):
            return _busy(cb)
        telegram.answer_callback(cb["id"], "다른 내레이터 목소리로 다시 만들어요")
        telegram.clear_buttons(msg_id, "🎙 새 목소리로 다시 만드는 중(2~5분)")


def _accept_video(infos: list[dict], text: str) -> None:
    big = [i for i in infos if shorts.too_big(i)]
    if big:
        mb = max(int(i.get("file_size", 0)) for i in big) / 1024 / 1024
        telegram.send_text(f"영상이 너무 커요({mb:.0f}MB). 텔레그램 봇은 영상 하나당 20MB까지만 받을 수 있어요.\n"
                           "휴대폰 사진 앱에서 영상을 짧게 자르거나, 화질을 낮춰(예: 720p) 다시 보내 주세요.")
        return
    note = ""
    if len(infos) > shorts.MAX_VIDEOS:
        note = f"\n(영상은 {shorts.MAX_VIDEOS}개까지 써요. 앞의 {shorts.MAX_VIDEOS}개만 썼어요)"
        infos = infos[:shorts.MAX_VIDEOS]
    if not text.strip():
        db.kv_set("shorts_pending", json.dumps(infos))
        what = "영상 링크" if infos[0].get("url") else "영상"
        telegram.send_text(f"{what} {len(infos)}개 받았어요! 어떤 물품인지 이름을 보내 주세요. (예: 무선 미니 청소기)\n"
                           "둘째 줄부터 강조하고 싶은 점을 적어도 돼요." + note)
        return
    db.kv_set("shorts_pending", "")
    post_id = shorts.accept(infos, text)
    product = text.strip().partition("\n")[0]
    if background("쇼츠 대본", lambda: shorts.prepare(post_id)):
        fetch = "링크에서 영상을 내려받고 " if infos[0].get("url") else ""
        telegram.send_text(f"#{post_id} [{product}] 영상 {len(infos)}개 접수했어요. {fetch}영상을 보고 대본 쓰는 중… "
                           "(1~3분, 대본이 먼저 와요)" + note)
    else:
        telegram.send_text(f"#{post_id} 접수했어요. 지금 다른 작업 중이라 끝나면 '/make {post_id}' 로 시작해 주세요.")


# ---------- 명령 ----------

def _arg(text: str) -> str:
    """'/명령 나머지' 에서 나머지."""
    return text.partition(" ")[2].strip()


def _post_id_arg(text: str) -> int | None:
    a = _arg(text).split()
    return int(a[0]) if a and a[0].isdigit() else None


def cmd_help(text: str) -> None:
    lines = [
        "🛍 쇼핑쇼츠 만드는 법",
        "1. 영상을 보내면서 설명란(캡션)에 물품명을 적어 주세요. (예: 무선 미니 청소기)",
        "   영상 2~3개를 한 번에(앨범으로) 보내면 골라서 25~35초로 이어 붙여요.",
        "   둘째 줄부터 강조하고 싶은 점을 적어도 돼요. 영상은 20MB까지.",
        "2. 대본이 먼저 와요 → ✅ 영상 만들기 / 🔇 원본 소리 없이 만들기 / ✏️ 고치기 / 🔄 다른 버전",
        "3. 완성 영상 + 복사용 제목·설명·해시태그가 와요.",
        "",
        "🇨🇳 영상 찾기: 상품 사진을 올리거나 상품 제목을 붙여넣으면 더우인·샤오홍슈 중국어 검색어를 알려줘요. (/cn 상품제목 도 돼요)",
        "🔗 영상 링크: 더우인·샤오홍슈 영상 링크를 붙여넣으면 내려받아 쇼츠로 만들어요. 링크 아래 줄에 물품명(그 아래 강조점·링크번호, 선택).",
        "",
        "/make 번호 그 번호 대본 다시 받기",
        "/narrator 내레이터 목소리를 다음 영상부터 새로 고르기",
        "/handle 아이디 설명 맨 끝에 붙일 계정 아이디 정하기",
        "/linkno 쇼츠번호 링크번호 설명의 '프로필 링크 👉 ○번 검색' 번호 넣기 (예: /linkno 12 430)",
        "  (영상 보낼 때 설명란 둘째 줄에 430 처럼 숫자만 적어도 돼요)",
        "",
        "🔧 확인",
        "/status 서버 상태",
        "/health 서버 상태·저장공간",
        "/version 적용된 버전",
    ]
    telegram.send_text("\n".join(lines))


def cmd_cn(text: str) -> None:
    body = text.partition(" ")[2].strip() if " " in text.split("\n")[0] else text.partition("\n")[2].strip()
    if not body:
        telegram.send_text("상품 제목을 같이 보내 주세요. (예: /cn 무선 미니 청소기 핸디형 차량용)\n"
                           "→ 샤오홍슈에서 찾을 중국어 검색어를 알려드려요. 글만 붙여넣어도 돼요.")
        return
    telegram.send_text("🔎 샤오홍슈 중국어 검색어 찾는 중… (10초쯤)")
    xhs.reply_in_background(body)


def cmd_make(text: str) -> None:
    pid = _post_id_arg(text)
    row = db.get(pid) if pid else None
    if not row or row["channel"] != shorts.CHANNEL:
        telegram.send_text("쇼츠 번호를 같이 보내 주세요. (예: /make 12)")
        return
    if background("쇼츠 대본", lambda: shorts.prepare(pid)):
        telegram.send_text(f"#{pid} 대본 쓰는 중… (1~2분)")
    else:
        telegram.send_text("다른 작업 중이에요. 끝나면 다시 보내 주세요.")


def cmd_handle(text: str) -> None:
    h = _arg(text).lstrip("@").strip()
    if not h:
        cur = shorts.handle()
        telegram.send_text(f"설명 맨 끝에 붙는 계정 아이디: {cur or '(없음)'}\n바꾸려면: /handle 아이디  (예: /handle roomandtail_official)")
        return
    db.kv_set("shorts_handle", h)
    telegram.send_text(f"✅ 앞으로 설명 맨 끝에 @{h} 를 붙여요.")


def cmd_linkno(text: str) -> None:
    a = _arg(text).replace("번", " ").split()
    if len(a) == 2 and a[0].isdigit() and a[1].isdigit() and shorts.set_link_no(int(a[0]), a[1]):
        return
    telegram.send_text("쇼츠 번호와 프로필 링크 번호를 같이 보내 주세요. (예: /linkno 12 430)\n"
                       "→ 12번 쇼츠 설명에 '프로필 링크 클릭 👉 430번 검색!' 을 넣어 다시 보내요.")


def cmd_narrator(text: str) -> None:
    shorts.reset_narrator()
    telegram.send_text("🎙 다음 영상부터 내레이터 목소리를 새로 골라요. 마음에 들면 그 목소리가 계속 쓰여요.")


def _collect_channels() -> list[str]:
    return [n for n, c in CHANNELS.items() if c.sources or c.topics]


def cmd_collect(text: str) -> None:
    names = _collect_channels()
    want = _arg(text)
    name = want if want in names else (names[0] if names else None)
    if not name:
        telegram.send_text("자동 수집 소스가 있는 채널이 없어요.")
        return

    if background("이야기 후보", lambda: offer_candidates(CHANNELS[name])):
        telegram.send_text(f"[{CHANNELS[name].display_name}] 인터넷의 실제 육아 경험담을 찾아보고 이야기 후보 3개를 만들고 있어요 "
                           "(2~4분). 오면 번호를 골라 주세요.")
    else:
        telegram.send_text("지금 카드를 만드는 중이에요. 끝나면 다시 보내주세요.")


def cmd_tip(text: str) -> None:
    idea = _arg(text)
    name = next((n for n, c in CHANNELS.items() if c.topics), None)
    if not name or len(idea) < 4:
        telegram.send_text("사용법: /tip 만들고 싶은 주제 (예: /tip 첫 등원날 아빠의 눈물)")
        return

    if background("이야기 후보", lambda: offer_candidates(CHANNELS[name], idea)):
        telegram.send_text(f"'{idea}' 관련 실제 경험담을 찾아보고 이야기 후보 3개를 만들고 있어요(2~4분)…")
    else:
        telegram.send_text("지금 카드를 만드는 중이에요. 끝나면 다시 보내주세요.")


def cmd_style(text: str) -> None:
    if background("그림체 샘플", lambda: style_sample(_post_id_arg(text))):
        telegram.send_text("🎨 같은 장면을 다른 그림체(연필 스케치 등)로 그려 보고 있어요. 그림체마다 3장씩, 5~10분 걸려요.\n"
                           "샘플이라 게시물은 바뀌지 않아요. 다 오면 마음에 드는 번호를 눌러 주세요.")
    else:
        telegram.send_text("다른 작업 중이에요. 끝나면 다시 보내 주세요.")


def cmd_anim(text: str) -> None:
    pid = _post_id_arg(text) or db.latest_with_video()
    if not pid:
        telegram.send_text("사용법: /anim 글번호 (그 글의 그림으로 움직이는 그림 영상을 만들어요)")
    elif background("움직이는 그림 영상", lambda: animation_for(pid)):
        telegram.send_text(f"#{pid} 움직이는 그림 영상 만드는 중… (1~2분)")
    else:
        telegram.send_text("다른 작업 중이에요. 끝나면 다시 보내 주세요.")


def cmd_aianim(text: str) -> None:
    from . import aivideo
    if not aivideo.available():
        telegram.send_text("AI 애니메이션은 서버 .env 에 GEMINI_API_KEY 가 있어야 해요. Claude 대화의 안내를 봐 주세요.")
        return
    pid = _post_id_arg(text)
    if background("AI 애니메이션", lambda: ai_animation(pid)):
        telegram.send_text(("#" + str(pid) if pid else "마지막 그림체 샘플") +
                           " 그림 3컷을 AI로 움직이게 만드는 중… 컷마다 1~5분, 전부 5~15분 걸려요. (유료: 컷당 수백 원)")
    else:
        telegram.send_text("다른 작업 중이에요. 끝나면 다시 보내 주세요.")


def cmd_status(text: str) -> None:
    lines = []
    for name, ch in CHANNELS.items():
        if posting.delivery_only():
            lines.append(f"{name} (텔레그램 전달): 대본 확인 대기 {len(db.by_status('script_review', name))} · "
                         f"보낸 글 {len(db.by_status('delivered', name))} · "
                         f"실패 {len(db.by_status('failed', name))}")
        else:
            counts = {s: len(db.by_status(s, name)) for s in ("pending_review", "approved", "failed")}
            mode = "자동 게시" if posting.auto_mode(ch) else "승인 후 게시"
            lines.append(f"{name} ({mode}): 검수대기 {counts['pending_review']} · 예약 {counts['approved']} · "
                         f"실패 {counts['failed']}")
    telegram.send_text("\n".join(lines))


def cmd_health(text: str) -> None:
    telegram.send_text(maintenance.status_text(CHANNELS))


def cmd_version(text: str) -> None:
    vf = DATA_DIR / "version.txt"
    telegram.send_text(f"지금 적용된 버전: {vf.read_text(encoding='utf-8').strip()}" if vf.exists() else
                       "자동 업데이트가 아직 설치되지 않았어요. 서버에서 설치 명령을 한 번 실행해 주세요.")


def cmd_report(text: str) -> None:
    a = _arg(text)
    days = int(a) if a.isdigit() else 7
    errors = performance.collect(CHANNELS, force=True)
    for ch in CHANNELS.values():
        telegram.send_text(performance.report(ch, days))
    if errors:
        telegram.send_text("일부 성과를 못 가져왔어요:\n" + "\n".join(errors[:3]))


def cmd_igcheck(text: str) -> None:
    for ch in CHANNELS.values():
        telegram.send_text(instagram.diagnose(ch))


def cmd_whereami(text: str) -> None:
    from . import whereami
    telegram.send_text(whereami.report())


def cmd_voice(text: str) -> None:
    post_id = _post_id_arg(text) or db.latest_with_video()
    if post_id:
        voice_sample(post_id)
    else:
        telegram.send_text("사용법: /voice 글번호 (그 글의 릴스에 목소리를 입힌 샘플을 보내드려요)")


def cmd_voicepin(text: str) -> None:
    pid = _post_id_arg(text)
    row = db.get(pid) if pid else None
    cast = json.loads(row["script"]).get("voice_cast") if row and row["script"] else None
    if cast:
        roster = voice.pin_roster(cast)
        telegram.send_text("이 배역을 고정했어요. 다음 글부터 같은 역할은 이 목소리로 읽어요:\n" +
                           "\n".join(f"· {w}: {n}" for w, n in roster.items()))
    else:
        telegram.send_text("현재 고정 배역:\n" + "\n".join(f"· {w}: {n}" for w, n in voice.get_roster().items()) +
                           "\n\n마음에 든 릴스의 배역으로 바꾸려면 /voicepin 글번호")


# --- 자동 게시 관련(전달 모드에서는 안내만) ---

def cmd_pause(text: str) -> None:
    db.kv_set("posting_paused", "1")
    db.kv_set("retry_post", "")
    telegram.send_text("⏸ 인스타·유튜브 게시를 모두 멈췄어요(예약·재시도 포함). 다시 켜려면 /resume")


def cmd_resume(text: str) -> None:
    if posting.delivery_only():
        telegram.send_text("지금은 '텔레그램 전달 모드'라 봇이 직접 게시하지 않아요. 받은 파일로 인스타 앱에서 올려 주세요.")
        return
    db.kv_set("posting_paused", "0")
    telegram.send_text("▶️ 게시를 다시 켰어요. 예약된 글은 게시 시간에 올라가요. 멈추려면 /pause")


def cmd_auto(text: str) -> None:
    arg = _arg(text).lower()
    for ch in CHANNELS.values():
        if arg in ("on", "off", "켜", "꺼"):
            db.kv_set(f"auto:{ch.name}", "on" if arg in ("on", "켜") else "off")
    on = all(posting.auto_mode(ch) for ch in CHANNELS.values())
    telegram.send_text(
        ("🤖 자동 게시 켜짐: 만든 글이 미리보기와 함께 바로 예약되고, 게시 시간에 자동으로 올라가요.\n"
         "올리기 싫은 글은 미리보기의 '취소' 버튼을 누르세요.\n끄려면 /auto off")
        if on else
        "🙋 자동 게시 꺼짐: 글마다 승인 버튼을 눌러야 올라가요.\n켜려면 /auto on")


def cmd_retry(text: str) -> None:
    pid = _post_id_arg(text)
    if not pid or not db.get(pid):
        telegram.send_text("사용법: /retry 글번호")
        return
    if instagram.rate_limited_now():
        telegram.send_text("지금은 인스타 호출 한도에 걸려 있어요. 풀리면 자동으로 다시 올라가요.")
        return
    telegram.send_text(f"#{pid} 다시 게시합니다")
    posting.publish(pid)


def cmd_youtube(text: str) -> None:
    arg = _arg(text)
    if not youtube.configured():
        telegram.send_text("서버 .env 에 YT_CLIENT_ID 와 YT_CLIENT_SECRET 을 먼저 넣어야 해요. Claude 대화의 안내를 봐 주세요.")
    elif not arg:
        telegram.send_text("1) 아래 링크를 열고 유튜브 채널 계정으로 로그인 → 허용(경고가 나오면 '고급' → '이동')\n"
                           "2) '사이트에 연결할 수 없음' 화면이 나오면 정상이에요. 그 화면의 주소창 주소 전체를 복사해서\n"
                           "3) /youtube 복사한주소  처럼 보내 주세요.\n\n" + youtube.auth_url())
    else:
        try:
            youtube.finish_auth(arg)
            telegram.send_text("✅ 유튜브 연결 완료! 이제 인스타 게시 시간에 쇼츠도 자동으로 올라가요(끄기 /ytauto off).\n"
                               "구글 감사 전에는 올린 영상이 '비공개'로 잠겨요. 감사 신청은 Claude 대화의 안내를 봐 주세요.")
        except Exception as e:
            telegram.send_text(f"연결 실패: {e}\n/youtube 로 처음부터 다시 해 주세요.")


def cmd_ytauto(text: str) -> None:
    arg = _arg(text).lower()
    if arg in ("on", "off"):
        db.kv_set("yt_auto", arg)
    state = "켜짐" if posting.yt_auto() else ("꺼짐" if youtube.connected() else "꺼짐(유튜브 연결 전)")
    telegram.send_text(f"유튜브 쇼츠 자동 게시: {state}\n인스타 게시 시간에 쇼츠도 같이 올라가요. 끄기 /ytauto off · 켜기 /ytauto on")


COMMANDS = {
    "/start": cmd_help, "/help": cmd_help, "/make": cmd_make, "/narrator": cmd_narrator,
    "/handle": cmd_handle, "/linkno": cmd_linkno, "/cn": cmd_cn,
    "/collect": cmd_collect, "/tip": cmd_tip, "/style": cmd_style, "/anim": cmd_anim, "/aianim": cmd_aianim,
    "/status": cmd_status, "/health": cmd_health, "/version": cmd_version, "/report": cmd_report,
    "/igcheck": cmd_igcheck, "/whereami": cmd_whereami,
    "/voice": cmd_voice, "/voicepin": cmd_voicepin,
    "/pause": cmd_pause, "/stop": cmd_pause, "/resume": cmd_resume,
    "/auto": cmd_auto, "/retry": cmd_retry, "/youtube": cmd_youtube, "/ytauto": cmd_ytauto,
}


# ---------- 일반 메시지 ----------

SECRET_PATTERNS = [
    re.compile(r"^\s*[A-Z][A-Z0-9_]{2,}\s*=", re.M),          # .env 형식 줄
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),            # 텔레그램 봇 토큰
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),                  # Claude 키
    re.compile(r"\bIG[A-Za-z0-9]{100,}"),                     # 인스타 토큰
]


def _looks_like_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def _handle_message(msg: dict) -> None:
    if info := shorts.video_in(msg):  # 쇼핑쇼츠: 영상(1~3개) + 설명란 물품명
        if msg.get("media_group_id"):
            return _album_add(str(msg["media_group_id"]), info, msg.get("caption") or "")
        return _accept_video([info], msg.get("caption") or "")
    if photo := _photo_in(msg):  # 상품 사진 → 더우인·샤오홍슈 검색어
        if msg.get("media_group_id"):
            _album_add(str(msg["media_group_id"]), photo, msg.get("caption") or "")
            _albums[str(msg["media_group_id"])]["photos"] = True
            return None
        return _photo_search([photo], msg.get("caption") or "")
    text = (msg.get("text") or "").strip()
    reply_to = msg.get("reply_to_message", {}).get("message_id")
    if reply_to and (pid := db.kv_get(f"sfix_msg:{reply_to}")):  # 쇼츠 [✏️ 고치기]에 단 답장
        if background("쇼츠 대본", lambda: shorts.prepare(int(pid), feedback=text)):
            telegram.send_text(f"#{pid} 대본 고치는 중… (1~2분, 고친 대본이 다시 와요)")
        else:
            telegram.send_text("다른 작업 중이에요. 끝나면 같은 메시지에 다시 답장해 주세요.")
        return
    if reply_to and (pid := db.kv_get(f"fix_msg:{reply_to}")):  # 대본 [✏️ 고치기]에 단 답장
        if background("대본 고치기", lambda: revise(int(pid), text)):
            telegram.send_text(f"#{pid} 대본 고치는 중… (1~3분, 고친 대본이 다시 와요)")
        else:
            telegram.send_text("다른 작업 중이에요. 끝나면 같은 메시지에 다시 답장해 주세요.")
        return
    if reply_to and (pid := db.kv_get(f"feedback_msg:{reply_to}")):  # 완성본 [다시 쓰기]에 단 답장
        feedback = None if text in ("다시", "ㄱ") else text
        if background("다시 쓰기", lambda: prepare(int(pid), feedback)):
            telegram.send_text(f"#{pid} 대본부터 다시 쓰는 중… (대본이 먼저 와요)")
        else:
            telegram.send_text("다른 작업 중이에요. 끝나면 같은 메시지에 다시 답장해 주세요.")
        return
    if text.startswith("/"):
        name = text.split()[0].split("@")[0].lower()  # '/help@봇이름' 도 받는다
        handler = COMMANDS.get(name)
        if handler:
            handler(text)
        else:
            telegram.send_text("모르는 명령이에요. /help 로 목록을 볼 수 있어요.")
        return
    if _looks_like_secret(text):
        telegram.send_text(
            "설정값(토큰·키)처럼 보이는 메시지라 기사로 처리하지 않았어요.\n"
            "이 대화에 키를 보내면 안 돼요. 방금 메시지는 길게 눌러 삭제하고, 노출된 키는 재발급하는 걸 권해요."
        )
        return
    urls, rest = links.split_text(text)
    if urls:  # 더우인·샤오홍슈 등 영상 링크 → 내려받아 쇼츠로(나머지 줄 = 물품명·메모)
        return _accept_video([{"url": u} for u in urls], rest)
    pending = db.kv_get("shorts_pending")
    if pending and text:  # 영상만 먼저 왔으면 이 글이 물품명
        infos = json.loads(pending)
        return _accept_video(infos if isinstance(infos, list) else [infos], text)
    if text:  # 글만 보내면: 샤오홍슈에서 찾을 중국어 검색어
        telegram.send_text("🔎 샤오홍슈 중국어 검색어 찾는 중… (10초쯤)")
        return xhs.reply_in_background(text)
    telegram.send_text("쇼핑쇼츠를 만들려면 영상을 보내면서 설명란에 물품명을 적어 주세요. (/help)")

