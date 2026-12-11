import datetime as dt
import contextlib
from pathlib import Path
from zoneinfo import ZoneInfo

from src.douyin_updates import (DouyinUpdateMonitor, _cookie_login_age_days,
                                _fetch_failure_reason, configured_creators, douyin_profile_id)
from src.douyin_profile import fetch_profile_posts, parse_created_at, parse_profile_posts
from src.douyin_media import download_video_post, post_id_from_url
from scripts import check_douyin_profile
from ui import server


PROFILE = "https://www.douyin.com/user/MS4wLjABAAAAz-Nssy-G6nNshJODTK3VpEpjWsH1pMHODDPexGS5K-D6EAo5iASK_qCGRb7M5Rbe"


def test_cookie_login_age_does_not_expose_or_guess_secret():
    assert _cookie_login_age_days("sessionid=secret; login_time=1768458103597", 1796342400) == 322
    assert _cookie_login_age_days("sessionid=secret", 1796342400) is None
    assert _cookie_login_age_days("login_time=invalid", 1796342400) is None


def test_read_only_profile_check_reports_both_failures_without_secrets(tmp_path, monkeypatch, capsys):
    import requests

    config = tmp_path / "config.ini"
    config.write_text("[Cookie]\n抖音cookie = sessionid=secret\n", encoding="utf-8")
    urls = tmp_path / "URL_config.ini"
    urls.write_text(PROFILE + "\n", encoding="utf-8")
    monkeypatch.setattr(check_douyin_profile.DouyinUpdateMonitor, "_session",
                        lambda self: contextlib.nullcontext(None))
    monkeypatch.setattr(check_douyin_profile, "fetch_profile_posts",
                        lambda *args: (_ for _ in ()).throw(ValueError("抖音主页未返回可识别的作品列表")))
    response = requests.Response()
    response.status_code = 403
    monkeypatch.setattr(check_douyin_profile.DouyinUpdateMonitor, "_fetch_posts",
                        lambda *args: (_ for _ in ()).throw(requests.HTTPError(
                            "Cookie=secret", response=response)))
    monkeypatch.setattr(check_douyin_profile.DouyinUpdateMonitor, "_fetch_browser_posts",
                        lambda *args: (_ for _ in ()).throw(ValueError("浏览器回退不可用")))
    assert check_douyin_profile.main(["--config", str(config), "--urls", str(urls)]) == 1
    output = capsys.readouterr().out
    assert "主页：抖音主页未返回可识别的作品列表" in output
    assert "作品接口：HTTP 403" in output
    assert "浏览器：浏览器回退不可用" in output
    assert "secret" not in output


def test_douyin_creator_is_not_a_live_room(tmp_path, monkeypatch):
    config = tmp_path / "URL_config.ini"
    config.write_text(f"{PROFILE},UP主: 李大霄\n# {PROFILE},UP主: 停用\n", encoding="utf-8")
    monkeypatch.setattr(server, "ROOMS_FILE", config)
    assert configured_creators(config) == {PROFILE.rsplit("/", 1)[-1]: "李大霄"}
    assert server._rooms() == []
    creators = server._creators()
    assert creators[0]["platform"] == "抖音" and creators[0]["name"] == "李大霄"
    server._creator_change(creators[0]["id"], enabled=False)
    assert configured_creators(config) == {}
    server._creator_change(creators[0]["id"], enabled=True)
    assert configured_creators(config) == {PROFILE.rsplit("/", 1)[-1]: "李大霄"}


def test_profile_and_live_room_are_classified_by_url(tmp_path, monkeypatch):
    config = tmp_path / "URL_config.ini"
    config.write_text(
        f"{PROFILE}\nhttps://live.douyin.com/50141210842,主播: 李大霄\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "ROOMS_FILE", config)
    assert douyin_profile_id(PROFILE) == PROFILE.rsplit("/", 1)[-1]
    assert douyin_profile_id("https://live.douyin.com/50141210842,主播: 李大霄") is None
    assert configured_creators(config) == {PROFILE.rsplit("/", 1)[-1]: PROFILE.rsplit("/", 1)[-1]}
    assert [item["platform"] for item in server._creators()] == ["抖音"]
    assert [item["url"] for item in server._rooms()] == ["https://live.douyin.com/50141210842"]
    import pytest
    with pytest.raises(ValueError, match="抖音主页"):
        server._add_room(PROFILE, "李大霄")


def test_signed_feed_and_rejected_response_are_distinct(tmp_path, monkeypatch):
    started = dt.datetime(2026, 12, 4, tzinfo=ZoneInfo("Asia/Shanghai"))
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="", started_at=started)
    async def sign(url, headers):
        assert "sec_user_id=sec-id" in url
        return "signed"
    monkeypatch.setattr("src.douyin_updates.get_xbogus", sign)

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"status_code": 0, "aweme_list": [{"aweme_id": "123", "create_time": 1}],
                    "has_more": 0}

    class Session:
        def get(self, url, **kwargs):
            assert kwargs["params"] == {"X-Bogus": "signed"}
            return Response()

    assert [item["aweme_id"] for item in monitor._fetch_posts(Session(), "sec-id")] == ["123"]
    assert monitor.cutoff == started.timestamp()

    class Rejected(Response):
        def json(self):
            return {"status_code": 0}

    class RejectedSession(Session):
        def get(self, url, **kwargs):
            return Rejected()

    import pytest
    with pytest.raises(ValueError, match="作品列表"):
        list(monitor._fetch_posts(RejectedSession(), "sec-id"))

    class Blocked(Response):
        def json(self):
            return {"status_code": 10003}

    class BlockedSession(Session):
        def get(self, url, **kwargs):
            return Blocked()

    with pytest.raises(ValueError) as failure:
        list(monitor._fetch_posts(BlockedSession(), "sec-id"))
    assert _fetch_failure_reason(failure.value) == "作品接口拒绝请求（状态码 10003）"


def test_later_feed_page_failure_keeps_successful_first_page(tmp_path, monkeypatch):
    import requests

    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    async def sign(url, headers):
        return "signed"
    monkeypatch.setattr("src.douyin_updates.get_xbogus", sign)

    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"status_code": 0, "aweme_list": [{"aweme_id": "7651234567890"}],
                    "has_more": 1, "max_cursor": 123}

    class Session:
        calls = 0
        def get(self, url, **kwargs):
            self.calls += 1
            if self.calls == 2:
                raise requests.HTTPError("Cookie=secret")
            return Response()

    session = Session()
    assert [item["aweme_id"] for item in monitor._fetch_posts(session, "uid")] == ["7651234567890"]
    assert session.calls == 2


def test_pinned_old_post_does_not_hide_new_post(tmp_path, monkeypatch):
    config = tmp_path / "URL_config.ini"
    config.write_text(f"{PROFILE},UP主: 李大霄\n", encoding="utf-8")
    monitor = DouyinUpdateMonitor(
        url_config_path=str(config), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="",
        started_at=dt.datetime(2026, 12, 4, tzinfo=ZoneInfo("Asia/Shanghai")))
    submitted = []
    monkeypatch.setattr(monitor, "_session", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: [
        {"aweme_id": "pinned", "create_time": monitor.cutoff - 1},
        {"aweme_id": "new", "create_time": monitor.cutoff + 1},
    ])
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: submitted.append(args[0]))
    monkeypatch.setattr(monitor.stop_event, "wait", lambda _: monitor.stop_event.set())
    monitor._run()
    assert submitted == [(PROFILE.rsplit("/", 1)[-1], "new")]


def test_successful_scan_resets_previous_backoff(tmp_path, monkeypatch):
    config = tmp_path / "URL_config.ini"
    config.write_text(f"{PROFILE},UP主: 李大霄\n", encoding="utf-8")
    monitor = DouyinUpdateMonitor(
        url_config_path=str(config), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    uid = PROFILE.rsplit("/", 1)[-1]
    monitor.backoff[uid + ":delay"] = 1800
    monkeypatch.setattr(monitor, "_session", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(monitor, "_scan_creator", lambda *args: None)
    monkeypatch.setattr(monitor.stop_event, "wait", lambda _: monitor.stop_event.set())
    monitor._run()
    assert monitor.backoff == {}


def test_cookie_update_clears_backoff_and_is_used_without_restart(tmp_path, monkeypatch):
    config = tmp_path / "config.ini"
    config.write_text("[Cookie]\n抖音cookie = sessionid=new\n", encoding="utf-8")
    urls = tmp_path / "URL_config.ini"
    urls.write_text(f"{PROFILE},UP主: 李大霄\n", encoding="utf-8")
    monitor = DouyinUpdateMonitor(
        url_config_path=str(urls), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="", cookie="sessionid=old",
        cookie_config_path=str(config))
    uid = PROFILE.rsplit("/", 1)[-1]
    monitor.backoff[uid] = float("inf")
    monitor.backoff[uid + ":delay"] = 480
    seen = []
    monkeypatch.setattr(monitor, "_session", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(monitor, "_scan_creator", lambda *args: seen.append(monitor.cookie))
    monkeypatch.setattr(monitor.stop_event, "wait", lambda _: monitor.stop_event.set())
    monitor._run()
    assert seen == ["sessionid=new"]
    assert monitor.backoff == {}

    config.write_text("[Cookie\n", encoding="utf-8")
    monitor._refresh_cookie()
    assert monitor.cookie == "sessionid=new"


def test_processed_post_is_persisted_and_failure_remains_retryable(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    item = {"aweme_id": "987654321", "create_time": 1796371200, "desc": "观点", "video": {}}
    # A video object is present in real feed items; use a nonempty one here.
    item["video"] = {"play_addr": {"url_list": []}}
    monkeypatch.setattr(monitor, "_process_video", lambda *args: (_ for _ in ()).throw(RuntimeError()))
    monitor._process("account", "李大霄", item)
    assert monitor.state.get("account") is None

    monkeypatch.setattr(monitor, "_process_video", lambda *args: None)
    monitor._process("account", "李大霄", item)
    assert monitor.state["account"] == ["987654321"]
    assert '987654321' in monitor.state_path.read_text(encoding="utf-8")


def test_public_profile_parses_hydration_and_rejects_other_page():
    page = ('<script id="RENDER_DATA" type="application/json">'
            '%7B%22aweme_list%22%3A%5B%7B%22aweme_id%22%3A%227651234567890%22%2C'
            '%22desc%22%3A%22%E6%96%B0%E8%A7%86%E9%A2%91%22%2C'
            '%22create_time%22%3A1796371200%7D%5D%7D</script>')
    assert parse_profile_posts(page)[0]["desc"] == "新视频"

    class Response:
        url = "https://www.douyin.com/login"
        content = page.encode()
        text = page

        def raise_for_status(self):
            pass

    class Session:
        def get(self, url, **kwargs):
            return Response()

    import pytest
    with pytest.raises(ValueError, match="登录页"):
        fetch_profile_posts(Session(), "MS4wLjABAAAAexample")

    page = ('<script type="application/json">{"aweme_list":['
            '{"aweme_id":"7651234567890","author":{"sec_uid":"other"}},'
            '{"aweme_id":"7651234567891","author":{"sec_uid":"target"}}]}'
            '</script>')
    assert [item["aweme_id"] for item in parse_profile_posts(page, "target")] == ["7651234567891"]

    page = ('<script>const recommendation = "/video/7651234567899";</script>'
            '<a href="/note/7651234567891">图文</a>')
    assert [(item["aweme_id"], item["_kind"]) for item in parse_profile_posts(page)] == [
        ("7651234567891", "image")]

    unattributed = ('<script type="application/json">{"aweme_list":['
                    '{"aweme_id":"7651234567892","create_time":1796371200}]}</script>')
    assert parse_profile_posts(unattributed, "target")[0]["_needs_author_check"] is True


def test_invalid_or_millisecond_publish_times_are_normalized():
    assert parse_created_at(1796371200000) == 1796371200
    assert parse_created_at("1796371200") == 1796371200
    assert parse_created_at(float("nan")) is None
    assert parse_created_at(True) is None
    assert parse_created_at(10**20) is None
    assert parse_created_at("2026-12-04 10:00:00") == dt.datetime(
        2026, 12, 4, 10, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()


def test_first_scan_baselines_undated_posts_and_retries_new_ids(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    source = [{"aweme_id": "7651234567890", "create_time": None,
               "_kind": "video", "desc": "旧视频"}]
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: list(source))
    submitted = []
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: submitted.append(args[0]))
    monitor._scan_creator(None, "uid", "李大霄")
    assert submitted == []
    assert monitor.state["__baseline__"]["uid"] == ["7651234567890"]
    source.append({"aweme_id": "7651234567891", "create_time": None,
                   "_kind": "video", "desc": "新视频"})
    monitor._scan_creator(None, "uid", "李大霄")
    monitor._scan_creator(None, "uid", "李大霄")
    assert submitted == [("uid", "7651234567891"), ("uid", "7651234567891")]


def test_blocked_profile_uses_signed_feed_and_never_baselines_empty(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: (_ for _ in ()).throw(ValueError("blocked")))
    monkeypatch.setattr(monitor, "_fetch_posts", lambda *_: iter([{"aweme_id": "7651234567890",
        "create_time": monitor.cutoff + 1, "video": {"play_addr": {"url_list": []}}}]))
    jobs = []
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args[0]))
    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs == [("uid", "7651234567890")]
    assert monitor.state["__baseline__"]["uid"] == ["7651234567890"]

    monkeypatch.setattr(monitor, "_fetch_posts", lambda *_: (_ for _ in ()).throw(ValueError("denied")))
    import pytest
    with pytest.raises(ValueError, match="主页：响应格式无法解析；作品接口：响应格式无法解析"):
        monitor._scan_creator(None, "other", "另一个账号")
    assert "other" not in monitor.state["__baseline__"]


def test_both_douyin_fetch_failures_are_reported_without_secrets(tmp_path, monkeypatch):
    import pytest
    import requests

    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    response = requests.Response()
    response.status_code = 403
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts",
                        lambda *_: (_ for _ in ()).throw(requests.HTTPError(
                            "https://www.douyin.com/user/secret?cookie=secret", response=response)))
    monkeypatch.setattr(monitor, "_fetch_posts", lambda *_: (_ for _ in ()).throw(
        ValueError("Cookie=secret, URL=https://www.douyin.com/secret")))
    with pytest.raises(ValueError, match="主页：HTTP 403；作品接口：响应格式无法解析") as failure:
        monitor._scan_creator(None, "uid", "李大霄")
    assert "secret" not in str(failure.value)
    assert "uid" not in monitor.state.get("__baseline__", {})


def test_browser_fallback_on_403_preserves_verified_posts(tmp_path, monkeypatch):
    import json
    import requests
    import subprocess
    from types import SimpleNamespace

    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="", cookie="sessionid=secret")
    response = requests.Response()
    response.status_code = 403
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts",
                        lambda *_: (_ for _ in ()).throw(ValueError("抖音主页未返回可识别的作品列表")))
    monkeypatch.setattr(monitor, "_fetch_posts", lambda *_: (_ for _ in ()).throw(
        requests.HTTPError("Cookie=secret", response=response)))
    target = "MS4wLjABAAAAexample"
    def browser(command, **kwargs):
        assert command[0] == "node"
        payload = json.loads(kwargs["input"])
        assert payload["sec_uid"] == target and payload["cookie"] == "sessionid=secret"
        assert "secret" not in " ".join(command)
        return SimpleNamespace(stdout=json.dumps([
            {"aweme_id": "7651234567890", "create_time": monitor.cutoff + 1,
             "author": {"sec_uid": target}, "video": {"play_addr": {"url_list": []}}},
            {"aweme_id": "7651234567891", "author": {"sec_uid": "other"}},
        ]))
    monkeypatch.setattr(subprocess, "run", browser)
    jobs = []
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args[0]))
    monitor._scan_creator(None, target, "李大霄")
    assert jobs == [(target, "7651234567890")]
    assert monitor.state["__baseline__"][target] == ["7651234567890"]


def test_browser_failure_does_not_baseline_or_log_subprocess_secrets(tmp_path, monkeypatch):
    import requests
    import subprocess

    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    response = requests.Response()
    response.status_code = 403
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts",
                        lambda *_: (_ for _ in ()).throw(ValueError("抖音主页未返回可识别的作品列表")))
    monkeypatch.setattr(monitor, "_fetch_posts", lambda *_: (_ for _ in ()).throw(
        requests.HTTPError("cookie=secret", response=response)))
    def blocked(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0], stderr="cookie=secret")
    monkeypatch.setattr(subprocess, "run", blocked)
    import pytest
    with pytest.raises(ValueError, match="浏览器：浏览器回退不可用") as failure:
        monitor._scan_creator(None, "target", "李大霄")
    assert "secret" not in str(failure.value)
    assert "target" not in monitor.state.get("__baseline__", {})


def test_profile_link_from_another_author_is_never_queued(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    candidate = {"aweme_id": "7651234567899", "create_time": None,
                 "_kind": "video", "_needs_author_check": True}
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: [candidate])
    monkeypatch.setattr(monitor, "_fetch_post_detail", lambda *_: {
        "aweme_id": candidate["aweme_id"], "author": {"sec_uid": "another"}})
    monkeypatch.setattr(monitor, "_fetch_posts", lambda *_: iter([{
        "aweme_id": "7651234567891", "create_time": monitor.cutoff + 1,
        "video": {"play_addr": {"url_list": []}}}]))
    jobs = []
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args[0]))
    monitor._scan_creator(None, "target", "李大霄")
    assert jobs == [("target", "7651234567891")]
    assert "7651234567899" not in monitor.state["__baseline__"]["target"]


def test_corrupt_saved_state_does_not_skip_a_new_post(tmp_path, monkeypatch):
    output = tmp_path / "out"
    output.mkdir()
    (output / ".douyin_monitor_state.json").write_text(
        '{"__baseline__":{"uid":"bad"},"__first_seen__":{"uid":"bad"},'
        '"uid":"7651234567891"}', encoding="utf-8")
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(output),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    item = {"aweme_id": "7651234567891", "create_time": (monitor.cutoff + 1) * 1000,
            "video": {"play_addr": {"url_list": []}}}
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: [item])
    jobs = []
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args[-1]))
    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs[0]["create_time"] == monitor.cutoff + 1
    assert monitor.state["__baseline__"]["uid"] == [item["aweme_id"]]


def test_failed_state_writes_leave_baseline_and_first_seen_retryable(tmp_path, monkeypatch):
    import pytest

    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    posts = [{"aweme_id": "7651234567890", "create_time": None, "_kind": "video"}]
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: list(posts))
    jobs = []
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args))
    save_state = monitor._save_state
    monkeypatch.setattr(monitor, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        monitor._scan_creator(None, "uid", "李大霄")
    assert "__baseline__" not in monitor.state
    assert jobs == []

    monkeypatch.setattr(monitor, "_save_state", save_state)
    monitor._scan_creator(None, "uid", "李大霄")
    assert monitor.state["__baseline__"]["uid"] == ["7651234567890"]
    posts.append({"aweme_id": "7651234567891", "create_time": None, "_kind": "video"})
    monkeypatch.setattr(monitor, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        monitor._scan_creator(None, "uid", "李大霄")
    assert "__first_seen__" not in monitor.state
    assert jobs == []

    monkeypatch.setattr(monitor, "_save_state", save_state)
    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs[-1][0] == ("uid", "7651234567891")
    assert monitor.state["__first_seen__"]["uid"]["7651234567891"] == jobs[-1][-1]["create_time"]


def test_profile_video_is_downloaded_and_processed(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="x", api_base_url="", api_model="")
    called = []
    monkeypatch.setattr(monitor, "_process_video", lambda *args: called.append(args[-1]["aweme_id"]))
    monitor._process("uid", "李大霄", {"aweme_id": "7651234567891",
        "create_time": monitor.cutoff + 1, "desc": "新视频", "_kind": "video"})
    assert called == ["7651234567891"]
    assert monitor.state["uid"] == ["7651234567891"]


def test_state_save_failure_rolls_back_and_never_notifies(tmp_path, monkeypatch):
    notices = []
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="", publish_dynamic=lambda *a, **k: notices.append(a))
    monkeypatch.setattr(monitor, "_process_video", lambda *args: ("body", ["summary.png"], ()))
    first_seen = monitor.state.setdefault("__first_seen__", {}).setdefault("uid", {})
    first_seen["7651234567891"] = monitor.cutoff + 1
    monkeypatch.setattr(monitor, "_save_state", lambda: (_ for _ in ()).throw(OSError("disk full")))
    item = {"aweme_id": "7651234567891", "create_time": monitor.cutoff + 1, "_kind": "video"}
    monitor._process("uid", "李大霄", item)
    assert "uid" not in monitor.state
    assert first_seen["7651234567891"] == item["create_time"]
    assert notices == []


def test_notification_failure_does_not_redownload_on_next_scan(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="",
        publish_dynamic=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("queue down")))
    handled = []
    monkeypatch.setattr(monitor, "_process_video", lambda *args: (handled.append(1) or ("body", [], ())))
    item = {"aweme_id": "7651234567891", "create_time": monitor.cutoff + 1, "_kind": "video"}
    monitor._process("uid", "李大霄", item)
    assert monitor.state["uid"] == [item["aweme_id"]]
    assert item["aweme_id"] in monitor.state["__pending_notifications__"]["uid"]
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: [item])
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: handled.append(2))
    monitor._scan_creator(None, "uid", "李大霄")
    assert handled == [1]

    sent = []
    restarted = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="",
        publish_dynamic=lambda *args, **kwargs: sent.append((args, kwargs)) or 1)
    restarted._retry_pending_notifications("uid")
    assert len(sent) == 1
    assert restarted.state["__pending_notifications__"]["uid"] == {}
    assert restarted.state_path.is_file()


def test_profile_to_download_summary_and_notification_pipeline(tmp_path, monkeypatch):
    config = tmp_path / "URL_config.ini"
    config.write_text(f"{PROFILE},UP主: 李大霄\n", encoding="utf-8")
    notifications = []
    monitor = DouyinUpdateMonitor(
        url_config_path=str(config), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="x", api_base_url="", api_model="",
        publish_dynamic=lambda *a, **k: notifications.append((a, k)))
    post_id = "7651234567891"
    item = {"aweme_id": post_id, "create_time": monitor.cutoff + 1,
            "desc": "市场观点", "_kind": "video"}
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: [item])
    monkeypatch.setattr(monitor.pool, "submit", lambda key, callback, *args: callback(*args))
    downloaded = []

    def fake_download(url, folder, **kwargs):
        downloaded.append(url)
        video = folder / "投稿视频.mp4"
        video.write_bytes(b"video")
        return video

    def fake_summary(**kwargs):
        folder = kwargs["output_dir"]
        (folder / "视频逐字稿.md").write_text("观点", encoding="utf-8")
        kwargs["on_final_ready"]({"images": [str(folder / "内容总结.png")],
                                   "files": [str(folder / "视频逐字稿.md")]})
        return True

    monkeypatch.setattr("src.douyin_updates.download_video_post", fake_download)
    monkeypatch.setattr("src.douyin_updates.LiveTranscriber.process_recorded_video_parts", fake_summary)
    uid = PROFILE.rsplit("/", 1)[-1]
    monitor._scan_creator(None, uid, "李大霄")
    monitor._scan_creator(None, uid, "李大霄")
    assert downloaded == [f"https://www.douyin.com/video/{post_id}"]
    assert len(notifications) == 1
    assert "市场观点" in notifications[0][0][1]
    assert monitor.state[uid] == [post_id]
    assert post_id in monitor.state_path.read_text(encoding="utf-8")


def test_single_video_download_uses_exact_link_and_reuses_local_file(tmp_path, monkeypatch):
    import sys
    import types
    url = "https://www.douyin.com/video/7651234567891"
    calls = []

    class Downloader:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def download(self, urls):
            calls.extend(urls)
            (tmp_path / "投稿视频.mp4").write_bytes(b"test media")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=Downloader))
    assert post_id_from_url(url) == "7651234567891"
    assert download_video_post(url, tmp_path) == tmp_path / "投稿视频.mp4"
    assert download_video_post(url, tmp_path) == tmp_path / "投稿视频.mp4"
    assert calls == [url]
    import pytest
    with pytest.raises(ValueError):
        post_id_from_url("https://live.douyin.com/7651234567891")
    with pytest.raises(ValueError):
        post_id_from_url("https://www.douyin.com/note/7651234567891")


def test_undated_new_post_keeps_same_folder_on_retry(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    source = [{"aweme_id": "7651234567890", "create_time": None, "_kind": "video"}]
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: list(source))
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args))
    jobs = []
    monitor._scan_creator(None, "uid", "李大霄")
    source.append({"aweme_id": "7651234567891", "create_time": None, "_kind": "video"})
    monitor._scan_creator(None, "uid", "李大霄")
    first = jobs[-1][-1]["create_time"]
    monkeypatch.setattr("src.douyin_updates.time.time", lambda: first + 1000)
    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs[-1][-1]["create_time"] == first


def test_image_post_does_not_complete_when_all_images_fail(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    monkeypatch.setattr(monitor, "_session", lambda: contextlib.nullcontext(None))
    def fake_summary(**kwargs):
        (kwargs["output_dir"] / "内容总结.png").write_bytes(b"summary")
        (kwargs["output_dir"] / "思维导图.png").write_bytes(b"mindmap")
    monkeypatch.setattr("src.douyin_updates.LiveTranscriber.summarize_post", fake_summary)
    monitor._process("uid", "李大霄", {"aweme_id": "7651234567891",
        "create_time": monitor.cutoff + 1, "desc": "有配图", "_kind": "image",
        "images": [{"url_list": ["https://untrusted.invalid/1.jpg"]}]})
    assert "uid" not in monitor.state


def test_image_post_does_not_complete_with_one_missing_image(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="x", api_base_url="", api_model="")
    class Response:
        status_code = 200
        headers = {"Content-Type": "image/png"}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def raise_for_status(self):
            pass
        def iter_content(self, size):
            yield b"\x89PNG\r\n\x1a\nimage"
    class Session:
        headers = {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def get(self, url, **kwargs):
            return Response()
    monkeypatch.setattr(monitor, "_session", Session)
    summaries = []
    monkeypatch.setattr("src.douyin_updates.LiveTranscriber.summarize_post",
                        lambda **kwargs: summaries.append(kwargs))
    monitor._process("uid", "李大霄", {"aweme_id": "7651234567893",
        "create_time": monitor.cutoff + 1, "_kind": "image",
        "images": [{"url_list": ["https://p3.douyinpic.com/1.png"]},
                   {"origin_image": {"url_list": []}}]})
    assert "uid" not in monitor.state
    assert summaries == []


def test_image_post_streams_image_and_uses_note_link(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="x", api_base_url="", api_model="")

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield b"image bytes"

    class Session:
        def __init__(self):
            self.headers = {"Cookie": "session=secret"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            assert kwargs["stream"] is True
            assert kwargs["allow_redirects"] is False
            assert "Cookie" not in self.headers
            return Response()

    monkeypatch.setattr(monitor, "_session", Session)
    published = []
    monitor.publish_dynamic = lambda *args, **kwargs: published.append(args)

    def fake_summary(**kwargs):
        (kwargs["output_dir"] / "内容总结.png").write_bytes(b"summary")
        (kwargs["output_dir"] / "思维导图.png").write_bytes(b"mindmap")

    monkeypatch.setattr("src.douyin_updates.LiveTranscriber.summarize_post", fake_summary)
    monitor._process("uid", "李大霄", {"aweme_id": "7651234567891",
        "create_time": monitor.cutoff + 1, "desc": "有配图", "_kind": "image",
        "images": [{"display_image": {"url_list": ["https://p3.douyinpic.com/1.jpg"]}}]})
    assert monitor.state["uid"] == ["7651234567891"]
    folder = next((tmp_path / "out" / "李大霄").iterdir())
    assert (folder / "图片_001.jpg").read_bytes() == b"image bytes"
    assert "https://www.douyin.com/note/7651234567891" in published[0][1]


def test_image_post_retries_summary_from_saved_image(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="x", api_base_url="", api_model="")
    requests = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "image/png"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield b"\x89PNG\r\n\x1a\nimage"

    class Session:
        def __init__(self):
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            requests.append(url)
            return Response()

    monkeypatch.setattr(monitor, "_session", Session)
    summary_inputs = []

    def summarize(**kwargs):
        summary_inputs.append(kwargs["image_urls"])
        if len(summary_inputs) == 1:
            raise RuntimeError("总结接口暂时失败")
        (kwargs["output_dir"] / "内容总结.png").write_bytes(b"summary")
        (kwargs["output_dir"] / "思维导图.png").write_bytes(b"mindmap")

    monkeypatch.setattr("src.douyin_updates.LiveTranscriber.summarize_post", summarize)
    item = {"aweme_id": "7651234567892", "create_time": monitor.cutoff + 1,
            "desc": "有配图", "_kind": "image",
            "images": [{"origin_image": {"url_list": []},
                        "display_image": {"url_list": ["https://p3.douyinpic.com/2.png"]},
                        "download_url": "https://p3.douyinpic.com/2.png",
                        "url_list": ["https://p3.douyinpic.com/2.png"]}]}
    monitor._process("uid", "李大霄", item)
    assert "uid" not in monitor.state
    monitor._process("uid", "李大霄", item)
    assert monitor.state["uid"] == ["7651234567892"]
    assert requests == ["https://p3.douyinpic.com/2.png"]
    assert len(summary_inputs) == 2
    assert summary_inputs[1][0].startswith("data:image/png;base64,")
    folder = next((tmp_path / "out" / "李大霄").iterdir())
    assert (folder / "动态原文.md").read_text().count("![图片_001]") == 1


def test_image_detail_nested_in_image_post_info(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")

    async def sign(url, headers):
        return "signed"

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"aweme_detail": {"aweme_id": "7651234567891", "aweme_type": 68,
                "image_post_info": {"images": [{"url_list": ["https://p3.douyinpic.com/1.jpg"]}]}}}

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            return Response()

    monkeypatch.setattr("src.douyin_updates.get_xbogus", sign)
    monkeypatch.setattr(monitor, "_session", Session)
    assert monitor._resolve_post_detail("7651234567891")["images"][0]["url_list"] == [
        "https://p3.douyinpic.com/1.jpg"]


def test_non_video_cache_is_not_accepted(tmp_path, monkeypatch):
    import sys
    import types
    (tmp_path / "投稿视频.info.json").write_text("{}", encoding="utf-8")

    class Downloader:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def download(self, urls):
            (tmp_path / "投稿视频.mp4").write_bytes(b"video")

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=Downloader))
    assert download_video_post("https://www.douyin.com/video/7651234567891", tmp_path).suffix == ".mp4"


def test_media_redirect_outside_allowed_hosts_is_not_followed(tmp_path, monkeypatch):
    import sys
    import types
    calls = []

    class Response:
        status_code = 302
        headers = {"Location": "https://example.invalid/steal"}

        def close(self):
            pass

    class Session:
        def __init__(self):
            self.headers = {}
            self.proxies = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            calls.append((url, kwargs, dict(self.headers)))
            return Response()

    class Downloader:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def download(self, urls):
            (tmp_path / "投稿视频.mp4").write_bytes(b"video")

    monkeypatch.setattr("src.douyin_media.requests.Session", Session)
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=Downloader))
    download_video_post("https://www.douyin.com/video/7651234567891", tmp_path,
                        cookie="session=secret", play_urls=["https://v.douyinvod.com/video.mp4"])
    assert len(calls) == 1
    assert calls[0][1]["allow_redirects"] is False
    assert "Cookie" not in calls[0][2]


def test_media_redirect_inside_allowed_hosts_downloads_video(tmp_path, monkeypatch):
    import sys
    import types
    calls = []

    class Response:
        def __init__(self, redirect=False):
            self.status_code = 302 if redirect else 200
            self.headers = {"Location": "https://cdn.douyinvod.com/final.mp4"} if redirect else {
                "Content-Type": "video/mp4"}

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield b"video bytes" * 200

    class Session:
        def __init__(self):
            self.headers = {}
            self.proxies = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            calls.append(url)
            return Response(redirect=len(calls) == 1)

    monkeypatch.setattr("src.douyin_media.requests.Session", Session)
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=object))
    path = download_video_post("https://www.douyin.com/video/7651234567891", tmp_path,
                               play_urls=["https://v.douyinvod.com/start.mp4"])
    assert path.read_bytes() == b"video bytes" * 200
    assert calls == ["https://v.douyinvod.com/start.mp4", "https://cdn.douyinvod.com/final.mp4"]


def test_error_page_disguised_as_video_uses_fallback(tmp_path, monkeypatch):
    import sys
    import types
    fallback = []

    class Response:
        status_code = 200
        headers = {"Content-Type": "application/octet-stream"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield b"<html>login required</html>" * 100

    class Session:
        def __init__(self):
            self.headers = {}
            self.proxies = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            return Response()

    class Downloader:
        def __init__(self, options):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def download(self, urls):
            fallback.extend(urls)
            (tmp_path / "投稿视频.mp4").write_bytes(b"valid fallback")

    monkeypatch.setattr("src.douyin_media.requests.Session", Session)
    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=Downloader))
    url = "https://www.douyin.com/video/7651234567891"
    assert download_video_post(url, tmp_path, play_urls=["https://v.douyinvod.com/video.mp4"]).read_bytes() == b"valid fallback"
    assert fallback == [url]
    assert not (tmp_path / "投稿视频.mp4.part").exists()


def test_failed_post_stops_automatic_retries_after_three_attempts(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    post_id = "7651234567891"
    item = {
        "aweme_id": post_id,
        "create_time": monitor.cutoff + 1,
        "desc": "失败作品",
        "_kind": "video",
        "video": {"play_addr": {"url_list": []}},
    }

    class DownloadError(RuntimeError):
        pass

    monkeypatch.setattr(
        monitor, "_process_video",
        lambda *args: (_ for _ in ()).throw(DownloadError(
            "request failed https://signed.example/video?token=secret; sessionid=secret")),
    )
    for _ in range(3):
        monitor._process("uid", "李大霄", item)

    retry = monitor.state["__post_retries__"]["uid"][post_id]
    folder = next((tmp_path / "out" / "李大霄").iterdir())
    status = (folder / "处理状态.md").read_text(encoding="utf-8")
    assert retry["attempts"] == 3
    assert retry["status"] == "terminal"
    assert "自动重试已停止" in status
    assert "<媒体地址>" in status
    assert "secret" not in status


def test_douyin_scan_respects_retry_delay_and_terminal_state(tmp_path, monkeypatch):
    monitor = DouyinUpdateMonitor(
        url_config_path=str(tmp_path / "URL_config.ini"), output_root=str(tmp_path / "out"),
        interval_seconds=30, asr_model="small", language="zh", hotwords=[],
        api_key="", api_base_url="", api_model="")
    post_id = "7651234567891"
    item = {
        "aweme_id": post_id,
        "create_time": monitor.cutoff + 1,
        "_kind": "video",
        "video": {"play_addr": {"url_list": []}},
    }
    monitor.state["__baseline__"] = {"uid": []}
    monitor.state["__post_retries__"] = {
        "uid": {
            post_id: {
                "attempts": 1,
                "status": "waiting",
                "next_retry_at": 10**12,
            }
        }
    }
    jobs = []
    monkeypatch.setattr("src.douyin_updates.fetch_profile_posts", lambda *_: [item])
    monkeypatch.setattr(monitor.pool, "submit", lambda *args: jobs.append(args[0]))

    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs == []

    monitor.state["__post_retries__"]["uid"][post_id]["next_retry_at"] = 0
    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs == [("uid", post_id)]

    monitor.state["__post_retries__"]["uid"][post_id]["status"] = "terminal"
    monitor._scan_creator(None, "uid", "李大霄")
    assert jobs == [("uid", post_id)]
