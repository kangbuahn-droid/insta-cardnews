"""Instagram Graph API 로 캐러셀을 게시한다.

토큰에 맞는 주소(graph.instagram.com / graph.facebook.com)를 자동으로 찾는다.
순서: 이미지별 자식 컨테이너 생성 → 처리 완료 대기 → 캐러셀 컨테이너 → publish
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import httpx

from . import db
from .config import Channel, env

VERSION = env("IG_API_VERSION", "v23.0")
HOSTS = ["graph.instagram.com", "graph.facebook.com"]
_host_cache: dict[str, str] = {}


def resolve_host(token: str, user_id: str) -> tuple[str | None, str]:
    """토큰이 통하는 주소를 찾는다. (host, 마지막 오류) 반환.
    IG_GRAPH_HOST 를 지정하면 그 주소부터, 안 되면 다른 주소도 시도한다."""
    if token in _host_cache:
        return _host_cache[token], ""
    fixed = (env("IG_GRAPH_HOST") or "auto").strip()
    # 토큰 모양으로 바로 판별: EAA… = 페이스북 로그인 방식(graph.facebook.com), IG… = 인스타 로그인 방식
    # (한도에 걸린 순간 확인 호출이 실패해서 엉뚱한 주소로 보내던 문제 방지)
    # .env 의 IG_GRAPH_HOST 가 토큰 종류와 안 맞아도 토큰 모양을 우선한다.
    guess = "graph.facebook.com" if token.startswith("EAA") else "graph.instagram.com" if token.startswith("IG") else None
    if guess:
        if fixed not in ("", "auto", guess):
            print(f"[instagram] IG_GRAPH_HOST={fixed} 는 이 토큰과 맞지 않아 {guess} 를 씁니다", flush=True)
        _host_cache[token] = guess
        return guess, ""
    hosts = HOSTS if fixed in ("", "auto") else [fixed] + [h for h in HOSTS if h != fixed]
    last_err = ""
    for host in hosts:
        try:
            r = httpx.get(f"https://{host}/{VERSION}/{user_id}",
                          params={"fields": "id,username", "access_token": token}, timeout=20)
            data = r.json()
        except Exception as e:
            last_err = str(e)
            continue
        if "error" not in data:
            _host_cache[token] = host
            return host, ""
        last_err = data["error"].get("message", "")
    return None, last_err


class InstagramError(RuntimeError):
    pass


class RateLimited(InstagramError):
    """Meta 호출 한도 초과(코드 4, 17, 32, 613). 잠시 쉬었다가 다시 해야 함."""


RATE_CODES = {4, 17, 32, 613}
RATE_KEY = "ig_ratelimit_until"


def rate_limited_now() -> bool:
    until = db.kv_get(RATE_KEY)
    return bool(until and until > datetime.now().isoformat(timespec="seconds"))


def _mark_rate_limited(minutes: int = 60) -> None:
    db.kv_set(RATE_KEY, (datetime.now() + timedelta(minutes=minutes)).isoformat(timespec="seconds"))


def _token(channel: Channel) -> str:
    # 자동 갱신된 토큰이 있으면 그것을 우선 사용
    return db.kv_get(f"token:{channel.ig_token_env}") or channel.ig_token


def _call(method: str, path: str, token: str, **params) -> dict:
    host = _host_cache.get(token) or resolve_host(token, env("IG_USER_ID", "me"))[0]
    if not host:
        raise InstagramError("인스타 토큰이 어느 주소에서도 통하지 않아요. /igcheck 로 확인해 주세요.")
    params["access_token"] = token
    with httpx.Client(timeout=60) as client:
        r = client.request(method, f"https://{host}/{VERSION}/{path}", params=params if method == "GET" else None,
                           data=params if method == "POST" else None)
    data = r.json()
    if r.status_code >= 400 or "error" in data:
        err = data.get("error", {})
        if err.get("code") in RATE_CODES:
            _mark_rate_limited()
            raise RateLimited(f"{err.get('code')} {err.get('message', r.text)}")
        raise InstagramError(f"{err.get('code')} {err.get('message', r.text)}")
    return data


def _wait_ready(container_id: str, token: str, timeout: int = 300) -> None:
    deadline, wait = time.time() + timeout, 3.0
    while time.time() < deadline:
        status = _call("GET", container_id, token, fields="status_code,status").get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise InstagramError(f"컨테이너 {container_id} 처리 실패: {status}")
        time.sleep(wait)
        wait = min(wait * 1.6, 30)  # 확인 간격을 점점 늘려 호출 수를 줄인다
    raise InstagramError(f"컨테이너 {container_id} 처리 시간 초과")


def publish_carousel(channel: Channel, image_urls: list[str], caption: str) -> str:
    if not 2 <= len(image_urls) <= 10:
        raise InstagramError(f"캐러셀은 2~10장이어야 합니다(현재 {len(image_urls)}장)")
    token, user_id = _token(channel), channel.ig_user_id

    children = []
    for url in image_urls:
        child = _call("POST", f"{user_id}/media", token, image_url=url, is_carousel_item="true")
        children.append(child["id"])
    time.sleep(5)
    for cid in children:
        _wait_ready(cid, token)

    carousel = _call("POST", f"{user_id}/media", token,
                     media_type="CAROUSEL", children=",".join(children), caption=caption)
    _wait_ready(carousel["id"], token)
    published = _call("POST", f"{user_id}/media_publish", token, creation_id=carousel["id"])
    return published["id"]


def publish_reels(channel: Channel, video_url: str, caption: str) -> str:
    token, user_id = _token(channel), channel.ig_user_id
    container = _call("POST", f"{user_id}/media", token,
                      media_type="REELS", video_url=video_url, caption=caption, share_to_feed="true")
    _wait_ready(container["id"], token, timeout=600)  # 영상은 처리에 시간이 더 걸림
    published = _call("POST", f"{user_id}/media_publish", token, creation_id=container["id"])
    return published["id"]


def publishing_quota(channel: Channel) -> dict:
    """최근 24시간 게시 사용량."""
    return _call("GET", f"{channel.ig_user_id}/content_publishing_limit", _token(channel),
                 fields="quota_usage,config")


# 게시물 성과. 계정/토큰 종류에 따라 지원 지표가 달라서 큰 목록부터 줄여가며 시도한다.
INSIGHT_SETS = [
    ["reach", "saved", "shares", "likes", "comments", "follows", "profile_visits", "views"],
    ["reach", "saved", "shares", "likes", "comments", "follows"],
    ["reach", "saved", "shares", "likes", "comments"],
]


def media_insights(channel: Channel, media_id: str) -> dict[str, int]:
    token, last = _token(channel), None
    for metrics in INSIGHT_SETS:
        try:
            data = _call("GET", f"{media_id}/insights", token, metric=",".join(metrics))
        except InstagramError as e:
            last = e
            continue
        out = {}
        for m in data.get("data", []):
            values = m.get("values") or [{}]
            out[m["name"]] = int(values[0].get("value") or m.get("total_value", {}).get("value") or 0)
        return out
    raise last or InstagramError("insights 실패")


def followers_count(channel: Channel) -> int | None:
    try:
        return int(_call("GET", channel.ig_user_id, _token(channel), fields="followers_count")["followers_count"])
    except Exception:
        return None


def refresh_token_if_needed(channel: Channel) -> None:
    """장기 토큰(60일)을 50일마다 갱신. Instagram 로그인 방식에서만 동작."""
    if resolve_host(_token(channel), channel.ig_user_id)[0] != "graph.instagram.com":
        return
    key = f"token_refreshed_at:{channel.ig_token_env}"
    last = db.kv_get(key)
    if last and datetime.fromisoformat(last) > datetime.now() - timedelta(days=50):
        return
    with httpx.Client(timeout=30) as client:
        r = client.get("https://graph.instagram.com/refresh_access_token",
                       params={"grant_type": "ig_refresh_token", "access_token": _token(channel)})
    data = r.json()
    if "access_token" in data:
        db.kv_set(f"token:{channel.ig_token_env}", data["access_token"])
        db.kv_set(key, datetime.now().isoformat(timespec="seconds"))
        print(f"[instagram] {channel.name} 토큰 갱신 완료")
    else:
        print(f"[instagram] 토큰 갱신 실패: {data}")


def diagnose(channel: Channel) -> str:
    """/igcheck: 인스타 API 가 왜 막혔는지 자세한 오류를 보여준다."""
    token, user_id = _token(channel), channel.ig_user_id
    lines = [f"🔍 인스타 연결 점검 (IG_USER_ID {user_id}, 토큰 앞부분 {token[:4]}…, 길이 {len(token)})"]
    for host in HOSTS:
        for path in (user_id, "me"):
            try:
                r = httpx.get(f"https://{host}/{VERSION}/{path}",
                              params={"fields": "id,username", "access_token": token}, timeout=20)
                data = r.json()
            except Exception as e:
                lines.append(f"- {host}/{path}: 연결 실패 {e}")
                continue
            if "error" in data:
                e = data["error"]
                lines.append(f"- {host}/{path}: ❌ code {e.get('code')} / subcode {e.get('error_subcode')} / "
                             f"{e.get('type')}: {e.get('message')}")
            else:
                lines.append(f"- {host}/{path}: ✅ @{data.get('username')} ({data.get('id')})")
    return "\n".join(lines)
