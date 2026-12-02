"""
One-shot validation for the admin Usage dashboard.

Runs against a scratch local database:
  1. init_db() — creates all tables incl. ai_usage_events / user_usage_limits and runs migrations
  2. Seeds a superuser, a normal user, and sample usage/storage rows
  3. Calls every /api/admin/usage endpoint through the real FastAPI app (auth overridden)
  4. Asserts the numbers add up

Usage:
  DATABASE_URL=postgresql://localhost:5432/usage_dashboard_check venv/bin/python scripts/validate_usage_dashboard.py
"""

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "postgresql://localhost:5432/usage_dashboard_check")
os.environ.pop("DATABASE_FORCE_IPV4", None)


async def main() -> int:
    from app.database import AsyncSessionLocal, init_db
    from app.models.user import User
    from app.models.usage import AiUsageEvent, UserUsageLimit  # noqa: F401
    from app.services.ai_usage import record_ai_usage, enforce_ai_budget, get_month_ai_cost_usd

    print("== init_db ==")
    await init_db()

    admin_id = uuid.uuid4()
    user_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(User(id=admin_id, email="admin@test.local", password_hash="x",
                    full_name="Admin", is_active=True, is_superuser=True))
        db.add(User(id=user_id, email="user@test.local", password_hash="x",
                    full_name="Utente Uno", is_active=True, is_superuser=False))
        await db.commit()

    # Seed usage events through the real recording function (it opens its own session)
    now = datetime.now(timezone.utc)
    await record_ai_usage(
        user_id=str(user_id), module="meeting_analysis",
        provider="openrouter", model="anthropic/claude-sonnet-4",
        prompt_tokens=1000, completion_tokens=500,
        cost_usd=0.0105, cost_source="openrouter_exact",
        duration_ms=1200,
    )
    await record_ai_usage(
        user_id=str(user_id), module="osint_research",
        provider="tavily", model="tavily/search",
        request_units=2, cost_usd=0.016, cost_source="price_table",
        duration_ms=900,
    )
    await record_ai_usage(
        user_id=str(admin_id), module="contact_chat",
        provider="ollama", model="llama3.1:8b",
        prompt_tokens=800, completion_tokens=300,
        cost_usd=0.0, cost_source="free_local",
        duration_ms=3000,
    )

    # record_ai_usage must never raise — verify events actually landed
    async with AsyncSessionLocal() as db:
        from sqlalchemy import func as sa_func, select as sa_select
        n = (await db.execute(sa_select(sa_func.count()).select_from(AiUsageEvent))).scalar_one()
        assert n == 3, f"expected 3 events persisted, got {n}"

    # Backdated event (2h earlier) for the same user — must split into its own session
    async with AsyncSessionLocal() as db:
        db.add(AiUsageEvent(
            user_id=user_id, module="contact_chat", provider="openrouter",
            model="anthropic/claude-sonnet-4", prompt_tokens=200, completion_tokens=100,
            total_tokens=300, cost_usd=0.002, cost_source="pricing_table",
            request_units=1, status="success", created_at=now - timedelta(hours=2),
        ))
        await db.commit()

    print("== seeded 4 usage events (3 recent + 1 backdated 2h) ==")

    # Budget check: informational by default, hard block when enforced
    from app.services.ai_usage import rome_month_start_utc
    in_month_extra = 0.002 if (now - timedelta(hours=2)) >= rome_month_start_utc() else 0.0
    async with AsyncSessionLocal() as db:
        month_cost = await get_month_ai_cost_usd(db, str(user_id))
        assert abs(month_cost - (0.0265 + in_month_extra)) < 1e-9, f"month cost mismatch: {month_cost}"
        db.add(UserUsageLimit(user_id=user_id, monthly_ai_cost_limit_usd=0.001,
                              ai_enabled=True, enforced=True))
        await db.commit()

    async with AsyncSessionLocal() as db:
        u = await db.get(User, user_id)
        blocked = False
        try:
            await enforce_ai_budget(db, u)
        except Exception as e:
            blocked = True
            print(f"== budget enforcement blocks as expected: {getattr(e, 'detail', e)} ==")
        assert blocked, "enforced limit did not block"
        a = await db.get(User, admin_id)
        await enforce_ai_budget(db, a)  # no limit row -> must pass

    # Exercise the HTTP layer with real SQL
    from httpx import ASGITransport, AsyncClient
    from main import app
    from app.routers.admin_usage import require_admin
    from app.core.security import verify_token

    async with AsyncSessionLocal() as db:
        admin_obj = await db.get(User, admin_id)

    app.dependency_overrides[verify_token] = lambda: admin_obj
    app.dependency_overrides[require_admin] = lambda: admin_obj

    from urllib.parse import quote

    start = quote((now - timedelta(days=1)).isoformat())
    end = quote((now + timedelta(days=1)).isoformat())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        failures = []

        async def check(name: str, method: str, url: str, json_body=None):
            r = await (client.get(url) if method == "GET"
                       else client.post(url) if method == "POST"
                       else client.put(url, json=json_body) if method == "PUT"
                       else client.delete(url))
            ok = r.status_code == 200
            print(f"{'OK ' if ok else 'FAIL'} {method:6s} {name} -> {r.status_code}")
            if not ok:
                print("     ", r.text[:400])
                failures.append(name)
            return r

        r = await check("users", "GET", "/api/admin/usage/users")
        assert len(r.json()) == 2

        for gran in ("hour", "day", "week", "month"):
            r = await check(f"summary({gran})", "GET",
                            f"/api/admin/usage/summary?start={start}&end={end}&granularity={gran}")
        s = r.json()
        assert abs(s["totals"]["cost_usd"] - 0.0285) < 1e-9, s["totals"]
        assert s["totals"]["events"] == 4
        assert len(s["by_model"]) == 3
        assert len(s["by_module"]) == 3
        assert s["totals"]["tavily_credits"] == 2
        # Stacked-chart series: per-bucket-per-module costs must sum to the total
        tbm = s["timeseries_by_module"]
        assert sum(x["events"] for x in tbm) == 4
        assert abs(sum(x["cost_usd"] for x in tbm) - 0.0285) < 1e-9
        assert all(x["label"] for x in tbm)

        r = await check("summary(filtered)", "GET",
                        f"/api/admin/usage/summary?start={start}&end={end}&user_id={user_id}")
        s = r.json()
        assert s["totals"]["events"] == 3 and abs(s["totals"]["cost_usd"] - 0.0285) < 1e-9

        r = await check("events", "GET", f"/api/admin/usage/events?start={start}&end={end}&limit=50")
        assert len(r.json()) == 4

        # Sessions: user's 2 recent events (seconds apart) collapse into one session;
        # the backdated event (2h gap) must be its own session → 2 user + 1 admin.
        r = await check("sessions", "GET", f"/api/admin/usage/sessions?start={start}&end={end}&gap_minutes=30")
        body = r.json()
        assert body["gap_minutes"] == 30
        sess = body["sessions"]
        assert len(sess) == 3, f"expected 3 sessions, got {len(sess)}"
        user_sessions = [x for x in sess if x["user_id"] == str(user_id)]
        assert len(user_sessions) == 2
        recent = max(user_sessions, key=lambda x: x["started_at"])
        old = min(user_sessions, key=lambda x: x["started_at"])
        assert recent["events"] == 2 and abs(recent["cost_usd"] - 0.0265) < 1e-9
        assert {m["module"] for m in recent["modules"]} == {"meeting_analysis", "osint_research"}
        assert old["events"] == 1 and abs(old["cost_usd"] - 0.002) < 1e-9
        assert recent["registered_at"] is not None
        assert recent["started_at"] and recent["ended_at"]
        admin_sess = next(x for x in sess if x["user_id"] == str(admin_id))
        assert admin_sess["events"] == 1 and admin_sess["cost_usd"] == 0.0

        # Patterns: all 4 events land in valid Rome dow/hour cells, costs add up
        r = await check("patterns", "GET", f"/api/admin/usage/patterns?start={start}&end={end}")
        cells = r.json()["cells"]
        assert sum(c["events"] for c in cells) == 4
        assert all(1 <= c["dow"] <= 7 and 0 <= c["hour"] <= 23 for c in cells)
        assert abs(sum(c["cost_usd"] for c in cells) - 0.0285) < 1e-9

        r = await check("storage", "GET", "/api/admin/usage/storage")
        body = r.json()
        assert "category_totals" in body and "users" in body and "rates" in body

        # 503 acceptable when B2 is not configured in this environment
        r = await client.post("/api/admin/usage/storage/recompute")
        print(f"{'OK ' if r.status_code in (200, 503) else 'FAIL'} POST   storage/recompute -> {r.status_code}")
        if r.status_code not in (200, 503):
            failures.append("storage/recompute")

        # ── Historical backfill: seed pre-tracking artifacts and reconstruct ──
        from app.models.chatbot import ChatSession
        from app.models.project import Project
        from app.models.meeting import Meeting, MeetingAnalysis

        old = now - timedelta(days=30)
        async with AsyncSessionLocal() as db:
            proj = Project(name="Backfill test", owner_id=user_id, created_by=user_id)
            db.add(proj)
            await db.flush()
            cs = ChatSession(
                project_id=proj.id, user_id=user_id, title="storico",
                messages=[
                    {"role": "user", "content": "x" * 400},
                    {"role": "assistant", "content": "y" * 1200},
                ],
                turn_count=1, created_at=old,
            )
            m = Meeting(title="Riunione storica", created_by=user_id,
                        start_time=old, transcription=("parola " * 300).strip(), created_at=old)
            db.add_all([cs, m])
            await db.flush()
            db.add(MeetingAnalysis(meeting_id=m.id, analysis_type="ai_full",
                                   data={"resoconto": "z" * 2000}, created_at=old))
            await db.commit()

        r = await check("backfill/preview", "GET", "/api/admin/usage/backfill/preview")
        prev = r.json()
        assert prev["eligible_events"] == 3, prev  # chat + transcription + analysis
        assert prev["live_tracking_since"] is not None
        modules_found = {m["module"] for m in prev["per_module"]}
        assert modules_found == {"project_chatbot", "meeting_transcription", "meeting_analysis"}, modules_found

        r = await check("backfill/run", "POST", "/api/admin/usage/backfill/run")
        run1 = r.json()
        assert run1["inserted"] == 3, run1

        # Idempotency: a second run must not duplicate anything
        r = await check("backfill/run(2)", "POST", "/api/admin/usage/backfill/run")
        run2 = r.json()
        assert run2["inserted"] == 0 and run2["already_backfilled"] == 3, run2

        # Backfilled events appear in summary with their ORIGINAL historical date
        wide_start = quote((now - timedelta(days=40)).isoformat())
        r = await check("summary(with history)", "GET",
                        f"/api/admin/usage/summary?start={wide_start}&end={end}&granularity=month")
        s = r.json()
        assert s["totals"]["events"] == 7, s["totals"]  # 4 live + 3 backfilled
        srcs = {x["cost_source"] for x in s["by_cost_source"]}
        assert "backfill_estimate" in srcs, srcs
        # transcription must carry estimated audio duration (300 words ≈ 120s)
        assert s["totals"]["audio_seconds"] > 60, s["totals"]

        # OpenRouter reconciliation endpoint: 200 with data or 503 when key missing
        r = await client.get("/api/admin/usage/openrouter")
        print(f"{'OK ' if r.status_code in (200, 503) else 'FAIL'} GET    openrouter -> {r.status_code}")
        if r.status_code not in (200, 503):
            failures.append("openrouter")

        r = await check("limits(list)", "GET", "/api/admin/usage/limits")
        assert len(r.json()) == 1

        await check("limits(put)", "PUT", f"/api/admin/usage/limits/{user_id}",
                    json_body={"monthly_ai_cost_limit_usd": 25.0, "ai_enabled": True,
                               "enforced": False, "notes": "test"})
        await check("limits(delete)", "DELETE", f"/api/admin/usage/limits/{user_id}")
        r = await client.get("/api/admin/usage/limits")
        assert r.json() == []

    app.dependency_overrides.clear()

    if failures:
        print(f"\nVALIDATION FAILED: {failures}")
        return 1
    print("\nALL USAGE DASHBOARD CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
