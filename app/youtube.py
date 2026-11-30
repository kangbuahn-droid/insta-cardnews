"""유튜브 쇼츠 업로드 (YouTube Data API v3).

준비: .env 에 YT_CLIENT_ID, YT_CLIENT_SECRET (구글 클라우드의 'OAuth 클라이언트 - 데스크톱 앱').
연결: 텔레그램 /youtube → 링크 열고 허용 → 주소창 주소를 복사해 '/youtube 주소' 로 보내면 끝.
갱신 토큰은 data/posts.db 에 저장된다(.env 를 고칠 필요 없음).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from . import db
from .config import env

SCOPE = "https://www.googleapis.com/auth/youtube.upload"
REDIRECT = "http://localhost"
TOKEN_KEY = "yt_refresh_token"


class YouTubeError(RuntimeError):
    pass


def configured() -> bool:
    return bool(env("YT_CLIENT_ID") and env("YT_CLIENT_SECRET"))


def connected() -> bool:
    return configured() and bool(db.kv_get(TOKEN_KEY))


def auth_url() -> str:
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": env("YT_CLIENT_ID"), "redirect_uri": REDIRECT, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent",
    })


def finish_auth(pasted: str) -> None:
    """사용자가 붙여넣은 localhost 주소(또는 code)로 갱신 토큰을 받아 저장."""
    pasted = pasted.strip()
    code = parse_qs(urlparse(pasted).query).get("code", [None])[0] if "code=" in pasted else pasted
    if not code:
        raise YouTubeError("주소에서 code 를 찾지 못했어요. 주소창 주소 전체를 복사해 주세요.")
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": env("YT_CLIENT_ID"), "client_secret": env("YT_CLIENT_SECRET"),
        "redirect_uri": REDIRECT, "grant_type": "authorization_code"}, timeout=30)
    data = r.json()
    if "refresh_token" not in data:
        raise YouTubeError(f"연결 실패: {data.get('error_description') or data.get('error') or data}")
    db.kv_set(TOKEN_KEY, data["refresh_token"])


def _access_token() -> str:
    r = httpx.post("https://oauth2.googleapis.com/token", data={
        "refresh_token": db.kv_get(TOKEN_KEY), "client_id": env("YT_CLIENT_ID"),
        "client_secret": env("YT_CLIENT_SECRET"), "grant_type": "refresh_token"}, timeout=30)
    data = r.json()
    if "access_token" not in data:
        raise YouTubeError(f"유튜브 로그인이 만료됐어요. /youtube 로 다시 연결해 주세요. ({data.get('error')})")
    return data["access_token"]


def shorts_meta(script: dict) -> dict:
    """쇼츠 제목·설명·태그. 제목은 100자 이내 + #Shorts."""
    cover = script["slides"][0]
    title = re.sub(r"\s+", " ", cover["title"].replace("*", "")).strip()
    title = (title[:88] + " #Shorts").strip()
    tags = [t.lstrip("#") for t in script.get("hashtags", [])][:12]
    desc = (script["caption"].strip() + "\n\n" + " ".join(script.get("hashtags", [])) + " #Shorts")[:4900]
    return {"title": title, "description": desc, "tags": tags}


def upload(video: Path, meta: dict) -> str:
    """영상을 올리고 쇼츠 주소를 돌려준다."""
    token = _access_token()
    body = {
        "snippet": {"title": meta["title"], "description": meta["description"], "tags": meta["tags"],
                    "categoryId": env("YT_CATEGORY_ID", "22")},  # 22 = 인물/블로그
        "status": {"privacyStatus": env("YT_PRIVACY", "public"), "selfDeclaredMadeForKids": False,
                   "containsSyntheticMedia": True},  # AI 로 만든 그림·음악이 들어감
    }
    r = httpx.post("https://www.googleapis.com/upload/youtube/v3/videos",
                   params={"uploadType": "resumable", "part": "snippet,status"},
                   headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                            "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(video.stat().st_size)},
                   content=json.dumps(body), timeout=60)
    if r.status_code >= 400 or "location" not in r.headers:
        raise YouTubeError(f"업로드 시작 실패: {r.text[:300]}")
    up = httpx.put(r.headers["location"], content=video.read_bytes(),
                   headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, timeout=600)
    data = up.json()
    if up.status_code >= 400 or "id" not in data:
        raise YouTubeError(f"업로드 실패: {json.dumps(data, ensure_ascii=False)[:300]}")
    return f"https://youtube.com/shorts/{data['id']}"
