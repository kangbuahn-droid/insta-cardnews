"""텔레그램 보내기·받기(Bot API). 명령 처리는 commands.py 에 있다.

- send_candidates: 이야기 후보 3개 → 번호 버튼으로 고르기
- send_script : 그림 그리기 전 대본 확인. [✅ 그림 만들기][✏️ 고치기][🗑 버리기]
- send_package: 완성본 전달(기본). 카드 사진 → 릴스 영상 → 복사용 캡션 → 쇼츠 제목 → [다시 쓰기][버리기]
- send_review : 자동 게시 모드(DELIVERY_ONLY=off)에서만 쓰는 검수 요청. [승인][지금 게시][재작성][폐기]
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx

from . import db
from .config import env

API = "https://api.telegram.org/bot{token}/{method}"


def _token() -> str:
    return env("TELEGRAM_BOT_TOKEN", required=True)  # type: ignore[return-value]


def chat_id() -> str:
    return env("TELEGRAM_CHAT_ID", required=True)  # type: ignore[return-value]


def call(method: str, files: dict | None = None, http_timeout: float = 60, **params) -> dict:
    url = API.format(token=_token(), method=method)
    with httpx.Client(timeout=http_timeout) as client:
        if files:
            r = client.post(url, data=params, files=files)
        else:
            r = client.post(url, json=params)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method} 실패: {data}")
    return data["result"]


def send_text(text: str, **kwargs) -> dict:
    return call("sendMessage", chat_id=chat_id(), text=text[:4000], **kwargs)


def send_photos(images: list[Path]) -> None:
    """사진 여러 장을 앨범 하나로(최대 10장)."""
    media, files = [], {}
    for i, path in enumerate(images[:10]):
        key = f"img{i}"
        files[key] = (path.name, path.read_bytes(), "image/jpeg")
        media.append({"type": "photo", "media": f"attach://{key}"})
    call("sendMediaGroup", files=files, http_timeout=120, chat_id=chat_id(), media=json.dumps(media))


def send_documents(paths: list[Path], caption: str = "") -> None:
    """그림 원본을 압축 없이 파일로(10개씩 묶어서). 캡션은 첫 묶음 마지막 파일에."""
    paths = [p for p in paths if p.exists()]
    for start in range(0, len(paths), 10):
        chunk = paths[start:start + 10]
        if len(chunk) == 1:
            send_file(chunk[0], caption if start == 0 else "")
            continue
        media, files = [], {}
        for i, path in enumerate(chunk):
            key = f"doc{i}"
            files[key] = (path.name, path.read_bytes(), "application/octet-stream")
            item = {"type": "document", "media": f"attach://{key}"}
            if start == 0 and i == len(chunk) - 1 and caption:
                item["caption"] = caption[:1000]
            media.append(item)
        call("sendMediaGroup", files=files, http_timeout=180, chat_id=chat_id(), media=json.dumps(media))


def send_video(video: Path, caption: str, name: str | None = None, **params) -> dict:
    return call("sendVideo", files={"video": (name or video.name, video.read_bytes(), "video/mp4")}, http_timeout=180,
                chat_id=chat_id(), caption=caption[:1000], supports_streaming="true", **params)


def send_file(path: Path, caption: str, name: str | None = None, mime: str = "application/octet-stream") -> dict:
    """사진·영상을 압축하지 않고 파일 그대로 보낸다."""
    return call("sendDocument", files={"document": (name or path.name, path.read_bytes(), mime)}, http_timeout=180,
                chat_id=chat_id(), caption=caption[:1000])


def _buttons(*rows: list[tuple[str, str]]) -> dict:
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def send_package(post_id: int, channel_name: str, images: list[Path], caption: str,
                 video: Path | None = None, shorts_title: str = "", problems: list[str] | None = None) -> int:
    """직접 올릴 수 있게 완성본을 보낸다: 카드 사진 → 릴스 영상 → 복사용 캡션 → 버튼."""
    send_text(f"📦 [{channel_name}] #{post_id} 완성본이 도착했어요\n"
              "① 카드 사진 ② 릴스·쇼츠 영상 ③ 복사용 글 순서로 보내요.\n"
              "사진·영상은 길게 눌러 '저장'하고, 인스타 앱에서 올리면서 음악을 골라 주세요."
              + (f"\n⚠️ {', '.join(problems)}" if problems else ""))
    send_photos(images)
    if video:
        send_video(video, "② 릴스·쇼츠 영상 (인스타 릴스와 유튜브 쇼츠에 같이 쓰면 돼요)", name=f"reels-{post_id}.mp4")
    send_text("③ 인스타 캡션 (길게 눌러 복사)\n\n" + caption)
    if shorts_title:
        send_text("유튜브 쇼츠 제목 (복사용)\n\n" + shorts_title)
    msg = send_text(f"#{post_id} 마음에 안 들면 다시 쓰게 할 수 있어요. 다시 쓸 때 원하는 점을 같이 보내도 돼요.",
                    reply_markup=_buttons([("✏️ 다시 쓰기", f"rewrite:{post_id}"), ("🗑 버리기", f"discard:{post_id}")]))
    return msg["message_id"]


def send_script(post_id: int, channel_name: str, text: str, fixes: list[str] | None = None) -> int:
    """그림 그리기 전 대본 확인: 대본 글 + [✅ 그림 만들기][✏️ 고치기][🗑 버리기]."""
    head = f"📝 [{channel_name}] #{post_id} 대본이 나왔어요. 읽어 보고 괜찮으면 ✅ 를 눌러 주세요(그때 그림을 그려요)."
    if fixes:
        head += "\n(AI 검토에서 고친 곳: " + " / ".join(fixes[:3]) + ")"
    send_text(head)
    for i in range(0, len(text), 3500):  # 긴 대본은 나눠서
        send_text(text[i:i + 3500])
    msg = send_text(f"#{post_id} 대본 어때요? 고칠 곳은 ✏️ 를 누르고 답장으로 보내 주세요.\n"
                    "(예: '3장 더 웃기게', '아들을 딸로', 또는 위 대본을 복사해 직접 고쳐서 보내도 돼요)",
                    reply_markup=_buttons([("✅ 그림 만들기", f"draw:{post_id}")],
                                          [("✏️ 고치기", f"fix:{post_id}"), ("🗑 버리기", f"discard:{post_id}")]))
    return msg["message_id"]


def send_candidates(batch: int, channel_name: str, cands: list[dict], where: str) -> int:
    """이야기 후보 3개 + [1][2][3][다른 후보]."""
    lines = [f"💡 [{channel_name}] 이야기 후보예요. 마음에 드는 번호를 눌러 주세요."]
    if where:
        lines.append(f"(참고한 실제 경험담: {where}. 그대로 옮기지 않고 새 이야기로 바꿔 썼어요)")
    for i, c in enumerate(cands, start=1):
        lines += ["", f"{i}️⃣ {c['title']}", c["pitch"], f"└ 착안: {c['inspired_by']}"]
    nums = [(f"{i}번", f"pick{i}:{batch}") for i in range(1, len(cands) + 1)]
    msg = send_text("\n".join(lines), reply_markup=_buttons(nums, [("🔄 다른 후보 3개", f"more:{batch}")]))
    return msg["message_id"]


def send_style_choice(names: list[str], current: str) -> int:
    """그림체 고르기 버튼(번호는 샘플 순서와 같다)."""
    rows = [[(f"{'✅ ' if n == current else ''}{i}번 {n}", f"style:{i}")] for i, n in enumerate(names)]
    msg = send_text(f"앞으로 쓸 그림체를 골라 주세요. 지금: {current}\n(0번은 지금까지 쓰던 그림체예요)",
                    reply_markup=_buttons(*rows))
    return msg["message_id"]


def send_review(post_id: int, channel_name: str, images: list[Path], caption: str,
                video: Path | None = None, video_note: str = "", auto_note: str = "") -> int:
    """자동 게시 모드 전용: 미리보기 + 승인/게시 버튼."""
    send_photos(images)
    if video:
        send_video(video, f"릴스·쇼츠 미리보기 {video_note}",
                   reply_markup=json.dumps(_buttons([("▶️ 유튜브 쇼츠 업로드", f"yt:{post_id}"),
                                                     ("📥 쇼츠 파일·제목 받기", f"ytfile:{post_id}")])))
    if auto_note:  # 자동 예약: 미리보기 + 취소 버튼
        keyboard = _buttons([("🗑 취소(안 올리기)", f"discard:{post_id}"), ("🚀 지금 게시", f"now:{post_id}")],
                            [("✏️ 재작성", f"rewrite:{post_id}")])
        head = f"[{channel_name}] #{post_id} 자동 예약 · {auto_note}"
    else:
        keyboard = _buttons([("✅ 승인(예약)", f"approve:{post_id}"), ("🚀 지금 게시", f"now:{post_id}")],
                            [("✏️ 재작성", f"rewrite:{post_id}"), ("🗑 폐기", f"discard:{post_id}")])
        head = f"[{channel_name}] #{post_id} 검수 요청"
    msg = send_text(f"{head}\n\n{caption}", reply_markup=keyboard)
    return msg["message_id"]


def get_updates(wait: int = 25) -> list[dict]:
    offset = int(db.kv_get("tg_offset") or 0)
    # wait = 텔레그램 롱폴링 대기 시간(초)
    updates = call("getUpdates", http_timeout=wait + 15, offset=offset, timeout=wait,
                   allowed_updates=["message", "callback_query"])
    if updates:
        db.kv_set("tg_offset", str(updates[-1]["update_id"] + 1))
    allowed = str(chat_id())
    result = []
    for u in updates:
        chat = (u.get("message") or u.get("callback_query", {}).get("message") or {}).get("chat", {})
        if str(chat.get("id")) == allowed:  # 내 채팅방에서 온 것만 처리
            result.append(u)
    return result


def answer_callback(callback_id: str, text: str) -> None:
    try:
        call("answerCallbackQuery", callback_query_id=callback_id, text=text)
    except Exception:
        pass


def clear_buttons(message_id: int, note: str) -> None:
    try:
        call("editMessageReplyMarkup", chat_id=chat_id(), message_id=message_id,
             reply_markup=_buttons([(note, "noop")]))
    except Exception:
        pass
