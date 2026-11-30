"""실행 진입점.

python main.py run                         # 서버에서 계속 실행(텔레그램 + inbox + 예약 게시)
python main.py preview inbox/sample.txt    # AI 작성 + 이미지 렌더만 로컬에서 확인
python main.py preview --script examples/sample_script.json   # AI 없이 템플릿만 확인
python main.py collect ai_news             # 뉴스 수집만 테스트(AI 선별 포함, 카드는 안 만듦)
python main.py quota                       # 인스타 24시간 게시 사용량
python main.py report                      # 최근 7일 성과 리포트
"""
from __future__ import annotations

import argparse
import json
import time
import traceback
from pathlib import Path


WARNINGS: list[str] = []


def preflight() -> list[str]:
    """Check settings before starting. Messages are in English because the
    Lightsail browser terminal cannot show Korean characters."""
    import os
    import httpx

    problems = []
    for name in ("ANTHROPIC_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IG_USER_ID",
                 "IG_ACCESS_TOKEN", "S3_ENDPOINT_URL", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY",
                 "S3_BUCKET", "PUBLIC_BASE_URL"):
        value = os.getenv(name, "")
        if not value:
            problems.append(f"{name} is empty in .env")
        elif value != value.strip() or value.startswith(("'", '"')):
            problems.append(f"{name} has spaces or quotes around it in .env - remove them")
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if token:
        try:
            r = httpx.get(f"https://api.telegram.org/bot{token}/getMe", timeout=20)
            if r.status_code == 401 or r.status_code == 404:
                problems.append("TELEGRAM_BOT_TOKEN is wrong (Telegram says Unauthorized). "
                                "Copy the whole token from BotFather again, e.g. 123456789:AAH...")
        except Exception as e:
            print(f"[warn] could not check Telegram token: {e}", flush=True)
    ig_id = os.getenv("IG_USER_ID", "").strip()
    if ig_id and not ig_id.isdigit():
        problems.append(f"IG_USER_ID must be a number, not the account name ('{ig_id[:20]}')")
    ig_token = os.getenv("IG_ACCESS_TOKEN", "").strip()
    if ig_token and ig_id.isdigit():
        if "\u25cf" in ig_token or "*" in ig_token:
            problems.append("IG_ACCESS_TOKEN contains masked dots - use the Copy button in Meta, not drag-select")
        else:
            from app.instagram import resolve_host
            host, err = resolve_host(ig_token, ig_id)
            if host:
                print(f"[run] Instagram OK via {host}", flush=True)
            else:
                # 인스타 문제는 봇을 멈추지 않는다(카드 만들기·텔레그램은 계속). 시작 후 텔레그램으로 알린다.
                print(f"[warn] Instagram rejected IG_ACCESS_TOKEN / IG_USER_ID: {err[:100]}", flush=True)
                WARNINGS.append(f"인스타 연결 문제: {err[:150]}\n게시는 실패하지만 카드 만들기와 명령은 계속 돼요.")
    oa = os.getenv("OPENAI_API_KEY", "").strip()
    if not oa and not os.getenv("GEMINI_API_KEY", "").strip():
        print("[warn] OPENAI_API_KEY is empty - cards will be made without AI pictures", flush=True)
    elif oa:
        try:
            r = httpx.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {oa}"}, timeout=20)
            if r.status_code == 401:
                print("[warn] OPENAI_API_KEY is wrong (401) - cards will be made without AI pictures", flush=True)
            else:
                from app.images import _openai_models
                print(f"[run] OpenAI key OK, image models to try: {', '.join(_openai_models()[:4])}", flush=True)
        except Exception as e:
            print(f"[warn] could not check OpenAI key: {e}", flush=True)
    return problems


def cmd_run() -> None:
    from app import instagram, pipeline

    while problems := preflight():
        print("=" * 60)
        print("SETUP PROBLEM - the bot is waiting until you fix .env:")
        for p in problems:
            print("  -", p)
        print("Fix:  nano .env   then   docker compose up -d --force-recreate")
        print("=" * 60, flush=True)
        time.sleep(600)
    print("[run] settings OK", flush=True)
    try:
        from app import telegram
        from app.pipeline import BUSY_FILE
        if BUSY_FILE.exists():  # 재시작 때문에 끊긴 작업이 있었으면 알려준다
            interrupted = BUSY_FILE.read_text(errors="ignore") or "작업"
            BUSY_FILE.unlink(missing_ok=True)
            WARNINGS.append(f"봇이 다시 켜지면서 진행 중이던 '{interrupted}'이(가) 끊겼어요. 한 번 더 요청해 주세요.")
        telegram.send_text("✅ 봇이 시작됐어요" + ("".join("\n\n⚠️ " + w for w in WARNINGS)))
    except Exception as e:
        print(f"[warn] telegram start message failed: {e}", flush=True)

    print(f"[run] channels: {', '.join(pipeline.CHANNELS)}", flush=True)
    last_tick = 0.0
    while True:
        try:
            pipeline.handle_updates()  # 롱폴링(최대 25초 대기)
        except Exception:
            traceback.print_exc()
            time.sleep(5)
        if time.time() - last_tick >= 60:
            last_tick = time.time()
            try:
                pipeline.scheduled_work()
                pipeline.publish_due()
                pipeline.performance_due()
                for ch in pipeline.CHANNELS.values():
                    instagram.refresh_token_if_needed(ch)
            except Exception:
                traceback.print_exc()


def cmd_preview(source: str | None, script_path: str | None, channel_name: str | None) -> None:
    from app import ingest, renderer, writer
    from app.config import load_channels

    channels = load_channels()
    channel = channels[channel_name or next(iter(channels))]
    if script_path:
        script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    else:
        script = writer.write_script(channel, ingest.parse_file(Path(source)))
        print(json.dumps(script, ensure_ascii=False, indent=2))
    paths = renderer.render(channel, script, "preview")
    print("\n".join(str(p) for p in paths))
    print("\n--- 캡션 ---\n" + writer.full_caption(script))


def cmd_collect(channel_name: str) -> None:
    from app import collector
    from app.config import load_channels

    ch = load_channels()[channel_name]
    items, failed = collector.fetch_candidates(ch)
    print(f"후보 {len(items)}개, 실패한 피드 {len(failed)}개")
    for f in failed:
        print("  실패:", f)
    for it in collector.pick(ch, items, ch.per_collect):
        print(f"- [{it['source_name']}] {it['title']}\n  {it['url']}")


def cmd_report() -> None:
    from app import performance
    from app.config import load_channels

    channels = load_channels()
    for e in performance.collect(channels, force=True):
        print("error:", e)
    for ch in channels.values():
        print(performance.report(ch))


def cmd_quota() -> None:
    from app import instagram
    from app.config import load_channels

    for ch in load_channels().values():
        print(ch.name, instagram.publishing_quota(ch))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    p = sub.add_parser("preview")
    p.add_argument("source", nargs="?")
    p.add_argument("--script")
    p.add_argument("--channel")
    c = sub.add_parser("collect")
    c.add_argument("channel")
    sub.add_parser("quota")
    sub.add_parser("report")
    args = parser.parse_args()
    if args.cmd == "run":
        cmd_run()
    elif args.cmd == "preview":
        if not args.source and not args.script:
            parser.error("원본 파일 경로나 --script 를 지정하세요")
        cmd_preview(args.source, args.script, args.channel)
    elif args.cmd == "collect":
        cmd_collect(args.channel)
    elif args.cmd == "report":
        cmd_report()
    elif args.cmd == "quota":
        cmd_quota()
